"""The final settlement value of each expired index derivative series family,
from Cboe's published index histories: what quant-trading books the cash
settlement of an expired position at (data-ingest#44, its ADR-021).

`refdata.final_settlements (trading_class, expiry, value)`, one row per
trading class and expiry, `value` as published (NUMERIC, never a float):

| trading_class | settles on | value |
|---|---|---|
| SPX | monthly expiry, AM | S&P 500 Special Opening Quotation (Cboe `SET`) |
| SPXO | each expiry listed in `refdata.contracts`, AM | the same SOQ (`SET`) |
| ES, MES | quarterly expiry (Mar, Jun, Sep, Dec) | the same SOQ (`SET`) |
| RTY, M2K | quarterly expiry | Russell 2000 SOQ (Cboe `RLS`) |
| NQ, MNQ | quarterly expiry | Nasdaq-100 SOQ (Nasdaq `XQO`, through FRED) |
| SPXW | every NYSE trading day since 2022-05-16, PM | S&P 500 official close (Cboe `SPX`) |
| XSP | every NYSE trading day since 2022-05-16, PM | Mini-SPX official close (Cboe `XSP`), checked to be SPX / 10 |

The monthly expiry is the third Friday, or the trading day before when it is
a holiday (`_expiries.py`). For SPXW and XSP a row is written for every
trading day since daily expiries exist: the value is what an expiry of that
class on that day settled at, whatever was listed.

**SPXO**, the AM-settled weeklies listed since 9 November 2026, follow no rule
of dates: Cboe lists them as it goes. Their expiries are read from
`refdata.contracts` (`derivative-contracts`), which has a contract from the
first evening a stored chain shows it, weeks before it expires (#139). An
expiry no stored chain ever showed has no row.

**NQ and MNQ** settle on the Nasdaq-100 SOQ, which Nasdaq computes and
publishes as its index `XQO` ("Settle - NASDAQ-100"); FRED carries it as
`NASDAQXQO` since 17 April 2009, every trading day, read here from FRED's
CSV (`fredgraph.csv`, no key), and checked against FRED's `NASDAQ100`
close. That `XQO` is the SOQ is read off its name and its values, not a
specification: on 385 sessions to 10 December 2026 it was within 0.06 % of
`^NDX`'s open at the median (0.36 % at most) against 0.54 % of its close,
an opening value published daily. The FRED page states Nasdaq as the
source and its copyright; whether this use is covered was not checked.

**Origin.** `https://cdn.cboe.com/api/global/us_indices/daily_prices/
<SYMBOL>_History.csv`: the CSV behind Cboe's index pages, one value per day
(`SET` since 1998, `RLS` since 2007, `SPX` since 1975, `XSP` since 2009).
That `SET` is the SOQ was checked against its values, not read in a
specification: it follows the S&P 500's opening level every day (within a
few points of it on ordinary days), and Cboe's index of that name is the SPX
settlement value. Cboe's website terms apply: free to read, not to
redistribute; whether this use is covered was not checked with Cboe.

**All or none, never a guess.** A value is written only when:

- the expiry is a trading day of the NYSE calendar: the files carry rows
  for days that are not (a Sunday, 6 December 2026, repeating the Friday's
  value), which are never read;
- the file has a row for that exact day. A file that does not reach the day
  yet gives no row (the next run writes it); a file that goes past it
  without it is logged as an error, and gives no row either;
- it is plausible: an SOQ within 10 % of the same day's SPX (or RUT) close,
  XSP within a cent of SPX / 10. Otherwise an error, no row.

The rows of one expiry come from the same value, so ES and MES are written
together or not at all. Settlement values are not revised: an upsert, and a
routine run looks ten days back.
"""

from __future__ import annotations

import csv
import io
import logging
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

import pandas as pd
import psycopg
from psycopg import sql

from ._expiries import monthly_expiry, nyse_sessions
from ._intl_providers import _get
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.final_settlements")

CBOE_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/{symbol}_History.csv"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}"
#: Cboe symbols read: SOQs, and the closes they are checked against.
CBOE_SYMBOLS = ("SET", "RLS", "SPX", "XSP", "RUT")
#: Series read from FRED, under the name used here: Nasdaq's SOQ and close.
FRED_SERIES = {"XQO": "NASDAQXQO", "NDX": "NASDAQ100"}
SYMBOLS = CBOE_SYMBOLS + tuple(FRED_SERIES)

#: Trading class -> (Cboe series of its value, months it expires in).
AM_SETTLED: Dict[str, Tuple[str, Tuple[int, ...]]] = {
    "SPX": ("SET", tuple(range(1, 13))),
    "ES": ("SET", (3, 6, 9, 12)),
    "MES": ("SET", (3, 6, 9, 12)),
    "RTY": ("RLS", (3, 6, 9, 12)),
    "M2K": ("RLS", (3, 6, 9, 12)),
    "NQ": ("XQO", (3, 6, 9, 12)),
    "MNQ": ("XQO", (3, 6, 9, 12)),
}
#: Trading class -> Cboe series of its value, for the AM-settled classes whose
#: expiries are read from `refdata.contracts` instead of a rule.
AM_SETTLED_AS_LISTED: Dict[str, str] = {"SPXO": "SET"}
#: Classes listed later than their series begins: no row before. The Micro
#: E-minis were launched on 6 May 2019, the Russell 2000 E-mini moved to CME
#: on 10 July 2017 (it traded on ICE before, under other symbols).
LISTED_SINCE = {"MES": date(2019, 5, 6), "M2K": date(2019, 5, 6), "MNQ": date(2019, 5, 6),
                "RTY": date(2017, 7, 10)}
#: The close each SOQ is checked against, and how far from it it may be.
SOQ_CHECK = {"SET": "SPX", "RLS": "RUT", "XQO": "NDX"}
SOQ_TOLERANCE = Decimal("0.10")
#: SPX options expire every trading day since Tuesday and Thursday expiries
#: were added in April and May 2022; written from here on.
DAILY_SINCE = date(2022, 5, 16)
XSP_TOLERANCE = Decimal("0.01")

NEW_YORK = ZoneInfo("America/New_York")

Series = Dict[date, Decimal]


def parse_history(text: str) -> Series:
    """Date -> value of a Cboe history CSV: the `<SYMBOL>` column, or CLOSE
    when the file has OHLC. A day given twice with two values is dropped
    (logged): which one is right cannot be told."""
    reader = csv.DictReader(io.StringIO(text))
    fields = reader.fieldnames or []
    column = "CLOSE" if "CLOSE" in fields else (fields[-1] if fields else None)
    values: Series = {}
    conflicting = set()
    for row in reader:
        try:
            day = datetime.strptime(row["DATE"].strip(), "%m/%d/%Y").date()
            value = Decimal(row[column].strip())
        except (KeyError, ValueError, InvalidOperation, AttributeError):
            continue
        if not value.is_finite() or value <= 0:
            continue
        if day in values and values[day] != value:
            conflicting.add(day)
        values[day] = value
    for day in conflicting:
        logger.error("final-settlements: %s on %s is given twice with two values, not used", column, day)
        values.pop(day)
    return values


def parse_fred(text: str) -> Series:
    """Date -> value of a FRED `fredgraph.csv` (observation_date, <ID>). A
    day FRED leaves empty (a holiday) has no entry."""
    values: Series = {}
    for row in csv.DictReader(io.StringIO(text)):
        try:
            day = date.fromisoformat(row["observation_date"].strip())
            value = Decimal(list(row.values())[1].strip())
        except (KeyError, ValueError, InvalidOperation, AttributeError, IndexError):
            continue
        if value.is_finite() and value > 0:
            values[day] = value
    return values


def _value(series: Series, name: str, day: date) -> Optional[Decimal]:
    """The value of `day`, None when it is not published (yet, or at all)."""
    if day in series:
        return series[day]
    if series and min(series) < day < max(series):
        logger.error("final-settlements: %s has no value for %s, a trading day it goes past", name, day)
    return None


def settlement_rows(history: Dict[str, Series], start: date, end: date,
                    listed: Optional[Mapping[str, Sequence[date]]] = None) -> List[dict]:
    """Every (trading_class, expiry, value) with an expiry from `start` to
    `end` that can be stated, per the module's rules. `listed`: the expiries
    of the classes of `AM_SETTLED_AS_LISTED`."""
    rows: List[dict] = []
    # AM-settled: monthly and quarterly expiries.
    month = date(start.year, start.month, 1)
    while month <= end:
        expiry = monthly_expiry(month.year, month.month)
        if start <= expiry <= end:
            for name in sorted({series for series, _ in AM_SETTLED.values()}):
                value = _soq(history, name, expiry)
                if value is None:
                    continue
                for trading_class, (series, months) in AM_SETTLED.items():
                    if series == name and month.month in months and expiry >= LISTED_SINCE.get(trading_class, expiry):
                        rows.append({"trading_class": trading_class, "expiry": expiry, "value": value})
        month = date(month.year + month.month // 12, month.month % 12 + 1, 1)
    # AM-settled, on the expiries Cboe listed.
    for trading_class, expiries in (listed or {}).items():
        for expiry in sorted(d for d in set(expiries) if start <= d <= end):
            if not nyse_sessions(expiry, expiry):
                logger.error("final-settlements: %s lists an expiry on %s, not a trading day: not written",
                             trading_class, expiry)
                continue
            value = _soq(history, AM_SETTLED_AS_LISTED[trading_class], expiry)
            if value is not None:
                rows.append({"trading_class": trading_class, "expiry": expiry, "value": value})
    # PM-settled: every trading day.
    for day in nyse_sessions(max(start, DAILY_SINCE), end) if max(start, DAILY_SINCE) <= end else []:
        spx = _value(history["SPX"], "SPX", day)
        if spx is None:
            continue
        rows.append({"trading_class": "SPXW", "expiry": day, "value": spx})
        xsp = _value(history["XSP"], "XSP", day)
        if xsp is None:
            continue
        if abs(xsp - spx / 10) > XSP_TOLERANCE:
            logger.error("final-settlements: XSP %s on %s is not SPX %s / 10, not written", xsp, day, spx)
            continue
        rows.append({"trading_class": "XSP", "expiry": day, "value": xsp})
    return rows


def _soq(history: Dict[str, Series], name: str, expiry: date) -> Optional[Decimal]:
    value = _value(history[name], name, expiry)
    if value is None:
        return None
    check = history[SOQ_CHECK[name]].get(expiry)
    if check is not None and abs(value / check - 1) > SOQ_TOLERANCE:
        logger.error("final-settlements: %s %s on %s is too far from %s's close %s, not written",
                     name, value, expiry, SOQ_CHECK[name], check)
        return None
    return value


class FinalSettlements(Source):
    name = "final-settlements"
    description = "Final settlement value per expired index derivative series family: SOQs and official closes (Cboe, Nasdaq via FRED)"
    write_mode = WriteMode.UPSERT
    # After the close in New York (17:30 or 18:30 there). Cboe's file may
    # not have the day yet: the next runs write it, ten days back.
    schedule = "30 22 * * 1-5"
    lookback_days = 10

    table = TableSpec(
        schema="refdata",
        name="final_settlements",
        columns=(
            Column("trading_class", "TEXT", nullable=False),
            Column("expiry", "DATE", nullable=False),
            Column("value", "NUMERIC", nullable=False),
        ),
        primary_key=("trading_class", "expiry"),
        indexes=(("expiry",),),
    )
    #: The table the listed expiries are read from (schema, name).
    contracts = ("refdata", "contracts")

    def __init__(self, get: Callable[[str], str] = _get) -> None:
        self._get = get

    def fetch(self, window: Window) -> pd.DataFrame:
        raise TypeError(f"{self.name} reads refdata.contracts too: run it through frames(db, window)")

    def frames(self, db, window: Window) -> Iterator[pd.DataFrame]:
        start, end = self._span(window)
        with db.connect() as conn:
            listed = self._listed_expiries(conn, start, end)
        yield self._rows(start, end, listed)

    def _span(self, window: Window) -> Tuple[date, date]:
        today = datetime.now(NEW_YORK).date()
        start = date(1998, 1, 1) if window.full else (window.start or today - timedelta(days=self.lookback_days))
        return start, min(window.end or today, today)

    def _listed_expiries(self, conn: psycopg.Connection, start: date, end: date) -> Dict[str, List[date]]:
        """The expiries from `start` to `end` of the classes of
        `AM_SETTLED_AS_LISTED`, from the stored contracts."""
        if conn.execute("SELECT to_regclass(%s)", (".".join(self.contracts),)).fetchone()[0] is None:
            return {}
        found: Dict[str, List[date]] = {}
        for trading_class, expiry in conn.execute(
            sql.SQL("SELECT DISTINCT trading_class, expiry FROM {}.{} WHERE trading_class = ANY(%s) "
                    "AND expiry BETWEEN %s AND %s ORDER BY 1, 2").format(*map(sql.Identifier, self.contracts)),
            (list(AM_SETTLED_AS_LISTED), start, end),
        ):
            found.setdefault(trading_class, []).append(expiry)
        return found

    def _rows(self, start: date, end: date, listed: Mapping[str, Sequence[date]]) -> pd.DataFrame:
        history = {symbol: parse_history(self._get(CBOE_URL.format(symbol=symbol))) for symbol in CBOE_SYMBOLS}
        for name, series in FRED_SERIES.items():
            history[name] = parse_fred(self._get(FRED_URL.format(series=series)))
        rows = settlement_rows(history, start, end, listed)
        logger.info("final-settlements: %d values from %s to %s", len(rows), start, end)
        return pd.DataFrame(rows, columns=self.table.column_names)
