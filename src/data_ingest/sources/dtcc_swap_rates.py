"""Par swap rates of the day, from the swaps actually traded: the median fixed
rate of the spot-starting swaps reported to DTCC's repository, per tenor.

FRED has Treasury yields and the SOFR fixing but no swap curve, and dealer
quotes are not free. The trades are: a SOFR swap curve from 1 to 30 years
comes out of the 5,000 or so USD OIS swaps traded each day. It is what a
swaption's forward rate and annuity must be computed on (`dtcc-swaptions`
comes from the same file, so the two are consistent), and a swap curve next to
the Treasury one for anything else.

The euro has two, from the trades a US person is party to: the €STR curve
(about 400 usable swaps a day) and the Euribor one (about 1,300), the swap
EUR swaptions are written on. Thinner than SOFR at some tenors, which is what
the `trades` column is for.

A row is a (date, product, tenor): the median, the quartiles and the number
of trades behind it. The median, because the file mixes at-market swaps with
off-market ones (compressions, unwinds, legs of a package); what can be
recognised is removed first:

- only new trades (`NEWT` / `TRAD`);
- spot-starting: effective within a week of the execution date;
- no other payment (an upfront fee means an off-market rate) and not flagged
  as having non-standard terms;
- a maturity within three weeks of a whole number of years of the tenor grid.

A tenor with fewer than `MIN_TRADES` trades is not stored: no number is
better than a number resting on one trade.

A run writes a day at a time and says what each day gave: no file, a file with
no rate of a product, or how many tenors. `--product` limits it to some of the
curves, and `--dry-run` compares what it would write with what is stored
(docs/operations.md, "Backfilling the swap curves").
"""

from __future__ import annotations

import logging
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple

import pandas as pd
from psycopg import sql

from . import _dtcc_common as dtcc
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

if TYPE_CHECKING:
    from ..core.database import Database

logger = logging.getLogger("data_ingest.dtcc")

#: UPI FISN of the swaps a curve is built from -> their currency.
PRODUCTS: Mapping[str, str] = {
    "NA/Swap OIS USD": "USD",  # SOFR
    "NA/Swap OIS EUR": "EUR",  # €STR
    # Euribor, six months for most of them and three for the rest: the file's
    # product name does not tell them apart, and the median is the six-month
    # rate. It is the swap the EUR swaptions of `dtcc-swaptions` are on.
    "NA/Swap Fxd Flt EUR": "EUR",
}

TENORS_YEARS = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 25, 30)
MIN_TRADES = 3
_SPOT_START_DAYS = 7
_TENOR_TOLERANCE_YEARS = 0.06
#: A fixed rate outside (0, 25 %) is a notation error, not a swap rate.
_MAX_RATE = 0.25


def _tenor(effective: date, maturity: date) -> Optional[int]:
    years = (maturity - effective).days / 365.25
    for tenor in TENORS_YEARS:
        if abs(years - tenor) <= _TENOR_TOLERANCE_YEARS:
            return tenor
    return None


def parse_swap_rates(
    records: Iterable[dtcc.Record], report_date: date, products: Mapping[str, str] = PRODUCTS
) -> List[tuple]:
    """(date, product, currency, tenor, median, lower quartile, upper quartile,
    trades) rows, one per tenor with enough trades."""
    rates: Dict[tuple, List[float]] = defaultdict(list)
    for record in records:
        product = (record.get("UPI FISN") or "").strip()
        if product not in products:
            continue
        if (record.get("Action type") or "").strip() != "NEWT" or (record.get("Event type") or "").strip() != "TRAD":
            continue
        if dtcc.boolean(record.get("Non-standardized term indicator")) or dtcc.text(record.get("Other payment amount")):
            continue
        executed = dtcc.timestamp(record.get("Execution Timestamp"))
        effective = dtcc.iso_date(record.get("Effective Date"))
        maturity = dtcc.iso_date(record.get("Expiration Date"))
        rate = dtcc.number(record.get("Fixed rate-Leg 1"))
        if rate is None:
            rate = dtcc.number(record.get("Fixed rate-Leg 2"))
        if executed is None or effective is None or maturity is None or rate is None:
            continue
        if not 0.0 < rate < _MAX_RATE:
            continue
        if not 0 <= (effective - executed.date()).days <= _SPOT_START_DAYS:
            continue
        tenor = _tenor(effective, maturity)
        if tenor is not None:
            rates[(product, tenor)].append(rate)

    rows = []
    for (product, tenor), values in sorted(rates.items()):
        if len(values) < MIN_TRADES:
            continue
        lower, median, upper = statistics.quantiles(values, n=4, method="inclusive")
        rows.append((report_date, product, products[product], tenor, median, lower, upper, len(values)))
    return rows


def _weekday(day: date) -> str:
    return f"{day} ({day:%a})"


@dataclass
class DaysRead:
    """What the file of each day of a run gave, so that a hole in the table
    can be told from a hole in the run."""

    products: Sequence[str]
    #: Days without a file -> why.
    no_file: Dict[date, str] = field(default_factory=dict)
    #: Days with a file -> how many tenors of each product it gave.
    tenors: Dict[date, Dict[str, int]] = field(default_factory=dict)

    def lines(self) -> List[str]:
        lines = [f"{len(self.no_file) + len(self.tenors)} day(s) read: {len(self.tenors)} with a file, "
                 f"{len(self.no_file)} without"]
        lines += [f"  no file: {_weekday(day)}, {reason}" for day, reason in self.no_file.items()]
        for product in self.products:
            empty = [day for day, tenors in self.tenors.items() if not tenors[product]]
            weekdays = [str(day) for day in empty if day.weekday() < 5]
            line = f"  {product}: rates on {len(self.tenors) - len(empty)} day(s)"
            if len(empty) > len(weekdays):
                line += f"; a file but no rate on {len(empty) - len(weekdays)} weekend day(s)"
            if weekdays:
                line += f"; a file but no rate on {len(weekdays)} weekday(s): {', '.join(weekdays)}"
            lines.append(line)
        return lines

    def check(self) -> None:
        """Fails when not one past weekday of the run had a file: that is an
        upstream which refuses everything, or a range wholly in cold storage,
        not a run with nothing to write. The scheduled run always looks at
        four past weekdays or more, and holidays have a file too, so it does
        not fail here while DTCC answers."""
        # A file is written during the day after its own: yesterday's may not
        # be there yet.
        written_by = datetime.now(timezone.utc).date() - timedelta(days=2)
        missing = [day for day in self.no_file if day.weekday() < 5 and day <= written_by]
        if missing and not any(day.weekday() < 5 for day in self.tenors):
            raise RuntimeError(f"no file for any of the {len(missing)} past weekday(s) from {missing[0]} to "
                               f"{missing[-1]}; the last one: {self.no_file[missing[-1]]}")


#: (date, product, tenor) -> (currency, median, lower quartile, upper
#: quartile, trades): the key of the table, and the rest of its row.
Curve = Dict[Tuple[date, str, int], tuple]

#: How many of a product's changed rows a dry run lists, largest first.
_LISTED_CHANGES = 20


def _by_key(rows: Iterable[tuple]) -> Curve:
    return {(day, product, tenor): (currency, *values) for day, product, currency, tenor, *values in rows}


def compare(products: Sequence[str], stored: Curve, computed: Curve) -> List[str]:
    """Per product, how the rows computed again relate to the stored ones.
    Differences in basis points, never a rate: DTCC's terms do not clearly
    allow publishing its averages, and this text gets pasted into issues."""
    width = max(map(len, products))
    lines = [f"{'product':<{width}}  {'new':>6}  {'identical':>9}  {'different':>9}  {'stored only':>11}  largest difference"]
    changes: List[str] = []
    for product in products:
        ours = {key: row for key, row in computed.items() if key[1] == product}
        held = {key: row for key, row in stored.items() if key[1] == product}
        changed = []
        for key in ours.keys() & held.keys():
            if ours[key] != held[key]:
                rates = [1e4 * (new - old) for new, old in zip(ours[key][1:4], held[key][1:4])]
                changed.append((max(map(abs, rates)), key, rates, held[key][4], ours[key][4]))
        changed.sort(reverse=True)
        same = len(ours.keys() & held.keys()) - len(changed)
        largest = f"{changed[0][0]:.4f} bp" if changed else "none"
        lines.append(f"{product:<{width}}  {len(ours.keys() - held.keys()):>6}  {same:>9}  {len(changed):>9}  "
                     f"{len(held.keys() - ours.keys()):>11}  {largest}")
        for _, (day, _, tenor), (median, lower, upper), before, after in changed[:_LISTED_CHANGES]:
            changes.append(f"  {day} {product} {tenor}Y: median {median:+.4f} bp, quartiles {lower:+.4f} and "
                           f"{upper:+.4f} bp, trades {before} -> {after}")
        if len(changed) > _LISTED_CHANGES:
            changes.append(f"  ... and {len(changed) - _LISTED_CHANGES} more rows of {product}")
    if changes:
        lines += ["changed rows, new minus stored:", *changes]
    lines.append("A run inserts the new rows, replaces the different ones, and leaves the \"stored only\" ones "
                 "(which the files no longer give) as they are.")
    return lines


class DtccSwapRates(Source):
    name = "dtcc-swap-rates"
    description = "Par swap rates by tenor (SOFR, €STR, Euribor; 1Y to 30Y): median fixed rate of the day's traded swaps, from DTCC"
    write_mode = WriteMode.UPSERT
    schedule = "35 5 * * *"
    lookback_days = 7

    table = TableSpec(
        schema="rates",
        name="dtcc_swap_rates",
        columns=(
            Column("date", "DATE", nullable=False),
            Column("product", "TEXT", nullable=False),
            Column("currency", "TEXT", nullable=False),
            Column("tenor_years", "INTEGER", nullable=False),
            Column("rate", "DOUBLE PRECISION", nullable=False),
            Column("rate_p25", "DOUBLE PRECISION", nullable=False),
            Column("rate_p75", "DOUBLE PRECISION", nullable=False),
            Column("trades", "INTEGER", nullable=False),
        ),
        primary_key=("date", "product", "tenor_years"),
        indexes=(("product", "tenor_years", "date"),),
    )

    products = tuple(PRODUCTS)

    def fetch(self, window: Window) -> pd.DataFrame:
        return self._frame([row for rows in self._read(window, DaysRead(self.products)) for row in rows])

    def frames(self, db: "Database", window: Window) -> Iterator[pd.DataFrame]:
        """A day at a time: a run that stops half-way keeps the days it wrote,
        and running it again writes the same rows over them."""
        read = DaysRead(self.products)
        for rows in self._read(window, read):
            yield self._frame(rows)
        for line in read.lines():
            logger.info("[%s] %s", self.name, line)
        read.check()

    def plan(self, db: "Database", window: Window) -> str:
        """Downloads and parses the window like a run, and compares the rows
        with the stored ones instead of writing them."""
        read = DaysRead(self.products)
        stored = self._stored(db, window)
        computed = _by_key(row for rows in self._read(window, read) for row in rows)
        return "\n".join([f"{self.name}: dry run over {window}, nothing written", *read.lines(),
                          *compare(self.products, stored, computed)])

    def _read(self, window: Window, read: DaysRead) -> Iterator[List[tuple]]:
        """The rows of each day of the window that has a file. Every day is
        noted in `read` and in the log, whatever it gave."""
        products = {name: PRODUCTS[name] for name in self.products}
        days = list(dtcc.window_days(window))
        if not days:
            # Every past range has days: this one starts after today.
            raise ValueError(f"{self.name}: no day to read from {window}, DTCC's files are of past days")
        for day in days:
            records = dtcc.fetch_day(day)
            if records is None:
                read.no_file[day] = dtcc.missing_reason(day)
                # Not published is the normal answer for today's file; in cold
                # storage, the day is lost.
                logger.log(logging.WARNING if dtcc.is_archived(day) else logging.INFO,
                           "[%s] %s: no file, %s", self.name, _weekday(day), read.no_file[day])
                continue
            rows = parse_swap_rates(records, day, products)
            read.tenors[day] = {product: sum(row[1] == product for row in rows) for product in products}
            logger.info("[%s] %s: %s, from %d messages", self.name, _weekday(day),
                        ", ".join(f"{product} {n} tenors" for product, n in read.tenors[day].items()), len(records))
            yield rows

    def _stored(self, db: "Database", window: Window) -> Curve:
        """The stored rows of the window, of this run's products."""
        days = list(dtcc.window_days(window))
        if not days or not db.table_exists(self.table):
            return {}
        query = sql.SQL("SELECT {} FROM {}.{} WHERE date BETWEEN %s AND %s AND product = ANY(%s)").format(
            sql.SQL(", ").join(map(sql.Identifier, self.table.column_names)),
            sql.Identifier(self.table.schema), sql.Identifier(self.table.name))
        with db.connect() as conn:
            return _by_key(conn.execute(query, (days[0], days[-1], list(self.products))).fetchall())

    def _frame(self, rows: List[tuple]) -> pd.DataFrame:
        return pd.DataFrame(rows, columns=self.table.column_names)
