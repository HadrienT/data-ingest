"""Daily settlement of every listed E-mini and Micro E-mini S&P 500,
Nasdaq-100 and Russell 2000 futures contract, from Yahoo Finance.

One row per contract and per trading day (the CME trade date), not a
continuous series: which contract a strategy holds, and when it rolls, stays
the strategy's decision (data-ingest#44). Contracts are the quarterly ones
(March, June, September, December) of ES, MES, NQ, MNQ, RTY and M2K, asked
from Yahoo by their contract symbol (ESH27.CME).

**Origin.** Yahoo's daily bar of the contract. Its "Close" is stored as the
settlement: on 7 to 10 December 2026 it matched ESZ26's one-minute prices of
14:59 to 15:00 Chicago time, the window CME settles the equity index futures
on, and not the last trade of 16:00. That is evidence, not a guarantee: Yahoo
does not document it, and CME's own settlement files could not be compared
(below). Volume is Yahoo's, for the contract.

**Why not CME.** CME publishes the settlements on its website and FTP, but
its Data Terms of Use forbid fetching them by a script, and its servers
answered 403 to every automated request from this machine (11 December
2026). CME DataMine sells the history. Yahoo's terms are those of every other
Yahoo source of this repository: personal use, no redistribution.

**What can be wrong.**

- Yahoo serves a contract only while it is listed: an expired contract is
  gone (ESU26 answered 404 three months after its expiry), and a contract
  appears some time after CME lists it (MESH27 from December 2025). So there
  is no history before this source ran, except the live contracts' own:
  ESZ26 back to 2021, the back months a year or less. A contract's last
  days are captured only by a run made before it expires.
- No open interest: Yahoo gives a contract's open interest as of now
  without saying which session it counts, so it is not stored against a day.
- Prices are rounded to the cent, which removes Yahoo's float32 noise
  (2675.600098) and nothing else: every tick of these contracts is a
  multiple of a cent.
- The volume of the latest session is often the previous session's
  repeated (ESZ26 and ESH27 on 10 December 2026, read the next day). The
  lookback rewrites the last fifteen days on every run, so a value Yahoo
  corrects later is corrected here; whether it always does was not seen.
  The settlement is the field to trust.
- Yahoo can answer nothing at all to a short window: on 31 December 2026
  every contract came back empty from 25 December on, and whole from
  24 December (#164). Hence a lookback of fifteen days, and a run that does
  not get the last session fails instead of passing for a success.
- A session's bar is final once the next session has started, so a run
  stores the days before today (New York) only: today's bar may still be
  moving. The run is in the morning, after the night session opened.
- `expiry` is the contract's last trading day: the third Friday of the
  contract month, or the trading day before when that Friday is a holiday
  (`_expiries.py`; ESM26 expired on Thursday 18 June 2026, Juneteenth).
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Dict, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

from ._expiries import monthly_expiry, nyse_sessions
from ._yfinance_common import download_daily_ohlcv
from ..core.source import Source, Window
from ..core.spec import Column, Dataset, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.index_futures")

#: The contract roots, as CME and IBKR name them (the trading class).
ROOTS = ("ES", "MES", "NQ", "MNQ", "RTY", "M2K")
#: The quarterly cycle: month code -> month.
QUARTER_MONTHS = {"H": 3, "M": 6, "U": 9, "Z": 12}
#: How many quarters past the current one are asked. CME lists ES further
#: out, but Yahoo had nothing beyond four quarters (December 2026: Z27 yes,
#: H28 404 for every root), and a symbol it does not have costs a 404.
QUARTERS_AHEAD = 4

NEW_YORK = ZoneInfo("America/New_York")


def contracts(since: date, today: date) -> Dict[str, Tuple[str, str, date]]:
    """Yahoo symbol -> (root, contract code, expiry) of every quarterly
    contract expiring from `since` to QUARTERS_AHEAD quarters after `today`."""
    out: Dict[str, Tuple[str, str, date]] = {}
    first = since.year * 4 + (since.month - 1) // 3
    last = today.year * 4 + (today.month - 1) // 3 + QUARTERS_AHEAD
    for index in range(first, last + 1):
        year, code_month = divmod(index, 4)[0], "HMUZ"[index % 4]
        expiry = monthly_expiry(year, QUARTER_MONTHS[code_month])
        if expiry < since:
            continue
        for root in ROOTS:
            code = f"{root}{code_month}{year % 100:02d}"
            out[f"{code}.CME"] = (root, code, expiry)
    return out


class IndexFuturesDaily(Source):
    name = "index-futures-daily"
    description = "Daily settlement per contract of the E-mini and Micro E-mini S&P 500, Nasdaq-100, Russell 2000 futures (Yahoo)"
    write_mode = WriteMode.UPSERT
    # Tuesday to Saturday morning in New York: the sessions of Monday to
    # Friday are closed and their bars final.
    schedule = "0 7 * * 2-6"
    schedule_timezone = "America/New_York"
    lookback_days = 15
    catch_up_on = "date"
    #: The whole table, and each root on its own (`index-futures-daily:MES`): when
    #: one root is late, its dataset says so, the whole table's does not (#65).
    coverage = (
        Dataset("index-futures-daily"),
        *(Dataset(f"index-futures-daily:{root}", where=(("root", root),)) for root in ROOTS),
    )

    table = TableSpec(
        schema="prices",
        name="index_futures_daily",
        columns=(
            Column("date", "DATE", nullable=False),
            Column("contract", "TEXT", nullable=False),
            Column("root", "TEXT", nullable=False),
            Column("expiry", "DATE", nullable=False),
            Column("open", "DOUBLE PRECISION"),
            Column("high", "DOUBLE PRECISION"),
            Column("low", "DOUBLE PRECISION"),
            Column("settlement", "DOUBLE PRECISION", nullable=False),
            Column("volume", "BIGINT"),
        ),
        primary_key=("date", "contract"),
        indexes=(("contract", "date"), ("root", "date")),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        today = datetime.now(NEW_YORK).date()
        start = date(2000, 1, 1) if window.full else (window.start or today)
        # Expired contracts are not served: from a full run, only the live ones.
        listed = contracts(today if window.full else start, today)
        logger.info("Fetching %d contracts from %s", len(listed), start)
        raw = download_daily_ohlcv(list(listed), start.isoformat(), (today + timedelta(days=1)).isoformat())
        frame = normalise(raw, listed, today)
        require_last_session(frame, start, today)
        return frame


def require_last_session(frame: pd.DataFrame, start: date, today: date) -> None:
    """Raises when no contract has the last session before `today`, if the
    window holds one: Airflow then tries again and shows a failed run, hours
    before a reader finds the day missing. These futures settle on NYSE's
    sessions only: CME's short sessions of the US holidays have none."""
    first, yesterday = max(start, today - timedelta(days=10)), today - timedelta(days=1)
    due = nyse_sessions(first, yesterday) if first <= yesterday else []
    if not due:
        return
    last = max(due)
    if frame.empty or max(frame["date"]) < last:
        got = "nothing" if frame.empty else f"nothing after {max(frame['date'])}"
        raise RuntimeError(f"index-futures-daily: Yahoo returned {got}, the session of {last} is due")


def normalise(raw: pd.DataFrame, listed: Dict[str, Tuple[str, str, date]], today: date) -> pd.DataFrame:
    """Yahoo's rows -> the table's: sessions before `today` only, a row
    without a close dropped (a NaN settlement is no settlement)."""
    columns = IndexFuturesDaily.table.column_names
    if raw.empty:
        return pd.DataFrame(columns=columns)
    frame = raw[raw["Ticker"].isin(listed) & raw["Close"].notna() & (raw["Date"] < today)].copy()
    frame["root"] = frame["Ticker"].map(lambda t: listed[t][0])
    frame["contract"] = frame["Ticker"].map(lambda t: listed[t][1])
    frame["expiry"] = frame["Ticker"].map(lambda t: listed[t][2])
    frame = frame[frame["Date"] <= frame["expiry"]]
    # Yahoo's prices are float32: 2675.6 arrives as 2675.600098. Every tick
    # of these contracts is a multiple of a cent.
    for col in ("Open", "High", "Low", "Close"):
        frame[col] = frame[col].round(2)
    frame = frame.rename(columns={"Date": "date", "Open": "open", "High": "high", "Low": "low",
                                  "Close": "settlement", "Volume": "volume"})
    return frame[columns].reset_index(drop=True)
