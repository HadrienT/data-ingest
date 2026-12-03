"""Daily OHLCV for the S&P 500 constituents, from yfinance.

The original pipeline this grew out of ran as a GCP Cloud Function writing to
BigQuery.

`close` is Yahoo's "Close": restated for later splits, not adjusted for
dividends (see `_yfinance_common`). Rows written before 2026-10 do not all
follow that: each was adjusted for the dividends known the day it was
downloaded (the bulk of the history in one load, then day by day), so the
return across an ex-date in that part is not reliable. `--full` rewrites the
whole table under the one convention.

A day without a quote has no row.

The universe is the S&P 500 as the membership history gives it (today's
members, and for two years those that left: see `_constituents`), plus
`EXTRAS`. It follows the index without a list to keep by hand.

The bars come from the download this source shares with `equity-raw-prices`,
`equity-dividends` and `equity-splits` (`_yahoo_daily`): one request to Yahoo
a day for the four.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import List, Optional
from zoneinfo import ZoneInfo

import pandas as pd
import pandas_market_calendars as mcal

from . import _yahoo_daily
from ._constituents import sp500_priced
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.sp500_prices")

MARKET_TZ = "America/New_York"
MARKET_CALENDAR = "NYSE"

#: What this table has always carried beside the index's members, and that
#: quant-modeling reads from it: indices, a few ETFs, front-month futures and
#: crypto pairs (which quote on weekends).
EXTRAS = (
    "^GSPC", "^DJI", "^IXIC", "^TYX", "^FCHI", "^GDAXI", "^FTSE", "^N225",
    "SPY", "QQQ", "IWM", "VTI", "URTH", "EEM", "TLT", "GLD",
    "CL=F", "BZ=F", "GC=F", "SI=F", "HG=F",
    "BTC-USD", "ETH-USD", "BNB-USD", "XRP-USD",
)

#: yfinance's capitalised names, mapped to the table's lowercase columns.
FIELDS = {
    "Date": "date",
    "Ticker": "ticker",
    "Open": "open",
    "High": "high",
    "Low": "low",
    "Close": "close",
    "Volume": "volume",
}


class SP500Prices(Source):
    name = "sp500-prices"
    description = "Daily OHLCV for S&P 500 constituents (yfinance)"
    write_mode = WriteMode.UPSERT
    # 22:00 UTC: 17:00 or 18:00 New York, after the 16:00 close whatever the
    # daylight saving. The batch runs its four sources together from here.
    schedule = "0 22 * * 1-5"
    batch = _yahoo_daily.BATCH
    lookback_days = 5
    catch_up_on = "date"

    table = TableSpec(
        schema="prices",
        name="sp500_daily",
        columns=(
            Column("date", "DATE", nullable=False),
            Column("ticker", "TEXT", nullable=False),
            Column("open", "DOUBLE PRECISION"),
            Column("high", "DOUBLE PRECISION"),
            Column("low", "DOUBLE PRECISION"),
            Column("close", "DOUBLE PRECISION"),
            Column("volume", "BIGINT"),
        ),
        primary_key=("date", "ticker"),
        # The primary key serves "everything on this date"; the common query is
        # "one ticker over a range", which needs the reverse order.
        indexes=(("ticker", "date"),),
    )

    def tickers(self) -> List[str]:
        return sorted(set(sp500_priced()) | set(EXTRAS))

    def fetch(self, window: Window) -> pd.DataFrame:
        tickers = self.tickers()
        logger.info("Fetching %s tickers", len(tickers))

        if window.full:
            start, end = date(2000, 1, 1), datetime.now(ZoneInfo(MARKET_TZ)).date()
        else:
            session = _last_trading_day().date()
            start, end = window.start or session, window.end or session

        raw = _yahoo_daily.download(start.isoformat())
        if raw.empty:
            return pd.DataFrame(columns=list(FIELDS.values()))
        # The shared download has more tickers, and days with an event but no
        # price: neither belongs here.
        priced = raw[["Open", "High", "Low", "Close"]].notna().any(axis=1)
        raw = raw[raw["Ticker"].isin(tickers) & (raw["Date"] <= end) & priced]
        return raw.rename(columns=FIELDS)[list(FIELDS.values())].reset_index(drop=True)


def _last_trading_day(reference_dt: Optional[datetime] = None) -> datetime:
    now = reference_dt or datetime.now(ZoneInfo(MARKET_TZ))
    try:
        calendar = mcal.get_calendar(MARKET_CALENDAR)
        schedule = calendar.schedule(start_date=(now - timedelta(days=10)).date(), end_date=now.date())
        if schedule.empty:
            raise ValueError("Empty market schedule")
        last_session = schedule.index[-1].to_pydatetime().date()
        return datetime.combine(last_session, datetime.min.time(), tzinfo=ZoneInfo(MARKET_TZ))
    except Exception as exc:
        logger.warning("Falling back to weekday logic: %s", exc)
        current = now - timedelta(days=1)
        while current.isoweekday() not in range(1, 6):
            current -= timedelta(days=1)
        return current
