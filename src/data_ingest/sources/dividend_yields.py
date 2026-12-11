"""Daily trailing dividend yield, from yfinance.

Exists specifically to unblock quant-modeling's vol-surface pipeline: Dupire
needs a dividend yield to convert spot into a forward, and until this
source existed there was nowhere to read one from -- the API called
yfinance live, on every request, for a number that changes at most a
handful of times a year.

yfinance has no bulk endpoint for this (unlike download_daily_ohlcv's
multi-ticker download): fast_info is a per-Ticker object, so this is a
per-ticker loop, same shape as options_chain.py's.  Same universe as
options-chain-snapshot by construction (import, not a second list to keep
in sync) -- this exists to serve the same tickers, and only those, until
something else needs it too. The index options (^SPX, ^XSP) are left out:
their forward comes from their own put-call parity, not from a yield.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional

import pandas as pd
import yfinance as yf

from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode
from ._constituents import all_members
from ._yfinance_common import download_daily_ohlcv, retry
from .options_chain import DEFAULT_TICKERS, is_index

logger = logging.getLogger("data_ingest.dividend_yields")


class DividendYields(Source):
    name = "dividend-yields"
    description = "Daily trailing dividend yield, option-chain universe and international equities (yfinance)"
    write_mode = WriteMode.UPSERT
    schedule = "0 22 * * 1-5"
    lookback_days = 1  # a point-in-time snapshot of "today's known trailing yield", not a series to backfill

    table = TableSpec(
        schema="prices",
        name="dividend_yields",
        columns=(
            Column("date", "DATE", nullable=False),
            Column("ticker", "TEXT", nullable=False),
            Column("trailing_yield", "DOUBLE PRECISION"),
        ),
        primary_key=("date", "ticker"),
        indexes=(("ticker", "date"),),
    )

    def tickers(self) -> List[str]:
        return [t for t in DEFAULT_TICKERS if not is_index(t)]

    def intl_tickers(self) -> List[str]:
        """The equities of `intl-equity-prices`' indices, each once (Airbus
        is in two of them), without the indices themselves."""
        return sorted({m.ticker for m in all_members() if m.kind == "equity"})

    def fetch(self, window: Window) -> pd.DataFrame:
        today = datetime.now(timezone.utc).date()
        rows = []
        for ticker in self.tickers():
            yield_value = _fetch_one_yield(ticker)
            if yield_value is not None:
                rows.append({"date": today, "ticker": ticker, "trailing_yield": yield_value})
        intl = self.intl_tickers()
        start = (today - timedelta(days=_HISTORY_DAYS)).isoformat()
        history = download_daily_ohlcv(intl, start, (today + timedelta(days=1)).isoformat(), actions=True)
        intl_yields = trailing_yields(history)
        for ticker, yield_value in intl_yields.items():
            rows.append({"date": today, "ticker": ticker, "trailing_yield": yield_value})
        logger.info("dividend-yields: %d international yields for %d equities", len(intl_yields), len(intl))

        if not rows:
            return pd.DataFrame(columns=self.table.column_names)
        return pd.DataFrame(rows)


#: Above this, treat the field as a data error rather than a real yield --
#: no equity or broad-index ETF legitimately yields 20%+ trailing.
_MAX_PLAUSIBLE_YIELD = 0.20


#: How far back the international download goes: a year, plus room for a
#: last close a few days old and for the check that the history spans it.
_HISTORY_DAYS = 400
#: A history must start this close to a year before its last close to give
#: a yield: a line listed in the year has had fewer than a year's dividends.
_YEAR = timedelta(days=365)
_YEAR_SLACK = timedelta(days=7)


def trailing_yields(history: pd.DataFrame) -> Dict[str, float]:
    """Per ticker, the dividends detached in the 365 days up to its last
    close, over that close, from `download_daily_ohlcv(..., actions=True)`
    rows (Date, Ticker, Close, Dividends). Dividends and close are in the
    unit Yahoo quotes the line in, so the ratio needs no conversion.

    No entry for a ticker without a close, whose history does not reach a
    year back, or whose yield is implausible. No dividend in a full year is
    a yield of zero: the company paid none."""
    out: Dict[str, float] = {}
    if history.empty:
        return out
    for ticker, rows in history.groupby("Ticker"):
        priced = rows[rows["Close"].notna() & (rows["Close"] > 0)]
        if priced.empty:
            logger.warning("dividend-yields: no close for %s, no row stored", ticker)
            continue
        last = priced.sort_values("Date").iloc[-1]
        last_day: date = last["Date"]
        if priced["Date"].min() > last_day - _YEAR + _YEAR_SLACK:
            logger.warning("dividend-yields: %s has under a year of history, no row stored", ticker)
            continue
        in_year = rows[(rows["Date"] > last_day - _YEAR) & (rows["Date"] <= last_day)]
        value = float(in_year["Dividends"].sum()) / float(last["Close"])
        if not (0.0 <= value <= _MAX_PLAUSIBLE_YIELD):
            logger.warning("dividend-yields: implausible yield %.4f for %s, no row stored", value, ticker)
            continue
        out[str(ticker)] = value
    return out


def _fetch_one_yield(ticker: str) -> Optional[float]:
    """trailingAnnualDividendYield from .info -- already a fraction (0.0074,
    not 7.4 or 0.74), unlike fast_info, which doesn't even carry a dividend
    yield field in current yfinance versions (silently returns None there,
    not an error -- caught once by actually running this against live data
    before trusting it).

    None, so no row, when Yahoo gives no value or an implausible one: a
    missing yield is not a zero one, and the consumer (options-chain-iv)
    falls back on the ticker's latest stored row rather than on no
    dividend at all."""
    info = retry(lambda: yf.Ticker(ticker).info, f"dividend-yields: {ticker}")
    if info is None:
        return None
    dy = info.get("trailingAnnualDividendYield")
    if dy is None:
        logger.warning("dividend-yields: no trailing yield for %s, no row stored", ticker)
        return None
    dy = float(dy)
    if not (0.0 <= dy <= _MAX_PLAUSIBLE_YIELD):
        logger.warning("dividend-yields: implausible yield %.4f for %s, no row stored", dy, ticker)
        return None
    return dy
