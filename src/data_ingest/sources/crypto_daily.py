"""Daily bars of crypto pairs, from Bitstamp's public OHLC endpoint.

For backtests on a crypto pair (quant-modeling's `/backtest`, data-ingest#21):
the engine wants, for each pair, the shape it gets for a stock in
`prices.raw_daily`, one row per day with open, high, low, close and volume as
quoted, and no row for a day without a quote.

**Origin.** `GET https://www.bitstamp.net/api/v2/ohlc/{pair}/?step=86400`, no
account, no key. Bitstamp is the venue the order book capture records
(`capture/bitstamp.py`), so these bars and the captured book describe the same
market. BTC/USD goes back to 18 August 2011, ETH/USD to 16 August 2017.
Bitstamp publishes no licence of its own for its market data: its general
terms of use apply. The rows are for this store's research and are not
redistributed.

**What a day is.** A bar is a UTC day, from 00:00 to 24:00 UTC: `date` is the
UTC day its first second belongs to (Bitstamp's `timestamp` is that
second). A crypto pair trades seven days a week, so "the next close" of the
engine is the close at 24:00 UTC of the next day, weekends included. The day
in progress is never stored: its bar is not closed, and a backtest would read
a close that is not one.

**No row for a day without a trade.** Bitstamp fills such a day with a bar
whose four prices are the previous close and whose volume is zero (30 in the
first thousand days of BTC/USD, 3 in the second thousand). That is not a
quote: it is left out, like a day a stock did not trade.

**Its own table**, not `prices.raw_daily`: a pair has a row on Saturdays and
Sundays, which, next to stocks that have none, would put weekend rows in a
table every consumer reads as trading days. `volume` is in the base currency
(bitcoins for BTC/USD), prices in the quote currency.

**Paging.** The endpoint returns at most 1,000 steps (`limit`, 1,001 is
refused) from `start`, the days without a bar included in the count: a
backfill asks for one thousand days at a time, from the first day, until it
reaches today. An empty page before a pair existed is not the end.

**What can be wrong.** Bitstamp is one venue: its price can differ from
another's by a few basis points, more in a stressed market. Early BTC/USD
days are thin (a few bitcoins a day in 2011) and their prices are those of a
small market.

Pairs: `CRYPTO_PAIRS` (comma-separated, Bitstamp's names), BTC/USD and
ETH/USD by default.
"""

from __future__ import annotations

import logging
import os
from datetime import date, datetime, timezone
from typing import Callable, List, Optional

import pandas as pd
import requests

from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.crypto_daily")

VENUE = "bitstamp"
OHLC_URL = "https://www.bitstamp.net/api/v2/ohlc/{pair}/"
DEFAULT_PAIRS = ("btcusd", "ethusd")
DAY = 86_400
#: The most steps one request returns.
PAGE = 1000
#: Before Bitstamp's first bar of any pair (BTC/USD, 18 August 2011).
FIRST_DAY = date(2011, 8, 1)
_TIMEOUT_S = 30


def pairs() -> List[str]:
    configured = os.getenv("CRYPTO_PAIRS", "")
    chosen = [p.strip().lower() for p in configured.split(",") if p.strip()]
    return chosen or list(DEFAULT_PAIRS)


def _get(pair: str, start: int) -> list:
    response = requests.get(
        OHLC_URL.format(pair=pair), params={"step": DAY, "limit": PAGE, "start": start}, timeout=_TIMEOUT_S
    )
    response.raise_for_status()
    return response.json()["data"]["ohlc"]


def bars(pair: str, first: date, today: date, get: Callable[[str, int], list] = _get) -> pd.DataFrame:
    """The closed days of `pair` from `first` to the day before `today`, the
    days without a trade left out."""
    start = int(datetime(first.year, first.month, first.day, tzinfo=timezone.utc).timestamp())
    end = int(datetime(today.year, today.month, today.day, tzinfo=timezone.utc).timestamp())
    rows = []
    while start < end:
        for bar in get(pair, start):
            at = int(bar["timestamp"])
            if not start <= at < end or float(bar["volume"]) == 0:
                continue
            rows.append({
                "venue": VENUE,
                "pair": pair,
                "date": datetime.fromtimestamp(at, tz=timezone.utc).date(),
                "open": float(bar["open"]),
                "high": float(bar["high"]),
                "low": float(bar["low"]),
                "close": float(bar["close"]),
                "volume": float(bar["volume"]),
            })
        start += PAGE * DAY
    frame = pd.DataFrame(rows, columns=CryptoDaily.table.column_names)
    return frame.drop_duplicates(subset=["date"], keep="last").reset_index(drop=True)


class CryptoDaily(Source):
    name = "crypto-daily"
    description = "Daily bars of crypto pairs, UTC days (Bitstamp)"
    write_mode = WriteMode.UPSERT
    # Every day: the market does not close. A quarter of an hour after the
    # UTC day it stores is over.
    schedule = "15 0 * * *"
    lookback_days = 5
    catch_up_on = "date"

    table = TableSpec(
        schema="prices",
        name="crypto_daily",
        columns=(
            Column("venue", "TEXT", nullable=False),
            Column("pair", "TEXT", nullable=False),
            Column("date", "DATE", nullable=False),
            Column("open", "DOUBLE PRECISION", nullable=False),
            Column("high", "DOUBLE PRECISION", nullable=False),
            Column("low", "DOUBLE PRECISION", nullable=False),
            Column("close", "DOUBLE PRECISION", nullable=False),
            Column("volume", "DOUBLE PRECISION", nullable=False),
        ),
        primary_key=("venue", "pair", "date"),
        indexes=(("pair", "date"),),
    )

    def fetch(self, window: Window, today: Optional[date] = None) -> pd.DataFrame:
        today = today or datetime.now(timezone.utc).date()
        first = FIRST_DAY if window.full or window.start is None else window.start
        frames, failed = [], []
        for pair in pairs():
            try:
                frame = bars(pair, first, today)
            except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
                # One pair failing does not take the others with it.
                logger.error("crypto-daily: %s failed: %s", pair, exc)
                failed.append(pair)
                continue
            logger.info("crypto-daily: %d days of %s from %s", len(frame), pair, first)
            frames.append(frame)
        if failed and not frames:
            raise RuntimeError(f"crypto-daily: every pair failed: {failed}")
        frames = [f for f in frames if not f.empty]
        if not frames:
            return pd.DataFrame(columns=self.table.column_names)
        return pd.concat(frames, ignore_index=True)
