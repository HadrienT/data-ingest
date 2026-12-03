"""Daily OHLCV for the CAC 40, DAX, FTSE 100 and Nikkei 225 — every
constituent and the index itself — from yfinance, like `sp500-prices`.

Prices are stored in the ISO currency of the line, recorded per row: London
lines quote in pence (GBp) and are divided by 100 into pounds; a few FTSE
constituents quote in USD or EUR and stay so. The currency is per ticker, not
per market, because of exactly those.

No options: Yahoo publishes option chains for US listings only, so these
markets have prices and nothing to calibrate a volatility surface on.

A row whose close is missing is dropped: Yahoo returns the current session
with a NaN close until it has settled, and a NaN stored in a DOUBLE column
survives every row count and poisons every later average.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import pandas as pd

from ._constituents import all_members
from ._yfinance_common import download_daily_ohlcv
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.intl_equity_prices")

FIELDS = {
    "Date": "date",
    "Ticker": "ticker",
    "Open": "open",
    "High": "high",
    "Low": "low",
    "Close": "close",
    "Volume": "volume",
}


class IntlEquityPrices(Source):
    name = "intl-equity-prices"
    description = "Daily OHLCV for CAC 40, DAX, FTSE 100, Nikkei 225 constituents and indices (yfinance)"
    write_mode = WriteMode.UPSERT
    # After London's close (16:30 local, 15:30/16:30 UTC); Tokyo and the
    # continent closed earlier. The lookback absorbs a late correction.
    schedule = "30 18 * * 1-5"
    lookback_days = 5
    catch_up_on = "date"

    table = TableSpec(
        schema="prices",
        name="intl_equity_daily",
        columns=(
            Column("date", "DATE", nullable=False),
            Column("ticker", "TEXT", nullable=False),
            Column("open", "DOUBLE PRECISION"),
            Column("high", "DOUBLE PRECISION"),
            Column("low", "DOUBLE PRECISION"),
            Column("close", "DOUBLE PRECISION"),
            Column("volume", "BIGINT"),
            Column("currency", "TEXT", nullable=False),
        ),
        primary_key=("date", "ticker"),
        indexes=(("ticker", "date"),),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        members = {m.ticker: m for m in all_members()}  # Airbus: same line, once
        today = datetime.now(timezone.utc).date()
        start = "2000-01-01" if window.full else (window.start or today).isoformat()
        end = (today + timedelta(days=1)).isoformat()
        logger.info("Fetching %s tickers from %s", len(members), start)
        raw = download_daily_ohlcv(list(members), start, end)
        if raw.empty:
            return raw
        return normalise(raw.rename(columns=FIELDS)[list(FIELDS.values())], members)


def normalise(frame: pd.DataFrame, members: dict) -> pd.DataFrame:
    """Drop unsettled rows; convert sub-unit quotes (pence) to the ISO currency."""
    frame = frame[frame["close"].notna() & frame["ticker"].isin(members)].copy()
    divisor = frame["ticker"].map(lambda t: members[t].divisor)
    for col in ("open", "high", "low", "close"):
        frame[col] = frame[col] / divisor
    frame["currency"] = frame["ticker"].map(lambda t: members[t].currency)
    return frame.reset_index(drop=True)
