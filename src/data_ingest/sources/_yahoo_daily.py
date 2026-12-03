"""The one daily Yahoo download of the US daily batch: `sp500-prices`,
`equity-raw-prices`, `equity-dividends` and `equity-splits`.

Leading underscore so the registry's auto-discovery skips this module.

The four read the same bars: the S&P 500 members are in every universe, and
`sp500-prices`' close is Yahoo's unadjusted one, which the three others
restate back to the day's quote with the splits that came after. Each used
to download its own universe, about 550 tickers four times a day. Now:

- one download a day, with the dividends and splits, of the union of their
  universes (`universe`), from far enough back for each of them
  (`LOOKBACK_DAYS`, the longest routine lookback of the four);
- kept for the process: each source takes its tickers and days out of it;
- the four share a `batch` (`Source.batch`), so Airflow runs them one after
  the other in one task, one process, and the download is made once. `ingest
  run --all` does the same.

A request that starts before the kept download (a backfill, a catch-up after
an outage longer than the lookback) downloads again from its own start.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Tuple

import pandas as pd

from ._yfinance_common import download_daily_ohlcv

logger = logging.getLogger("data_ingest.yahoo_daily")

#: The `Source.batch` of the four sources.
BATCH = "us-daily"
#: How far back the shared download goes at least: the routine lookback of
#: equity-dividends and equity-splits, the longest of the batch.
LOOKBACK_DAYS = 30

#: today (UTC, ISO) -> (first day downloaded, ISO; the rows).
_cache: Dict[str, Tuple[str, pd.DataFrame]] = {}


def universe() -> List[str]:
    """Every ticker of the batch: sp500-prices' and the share book's."""
    # Imported here: both modules import this one for `download`.
    from ._equity_raw_common import universe as share_universe
    from .sp500_prices import SP500Prices

    return sorted(set(SP500Prices().tickers()) | set(share_universe()))


def download(start: str) -> pd.DataFrame:
    """Yahoo's rows of the batch universe from `start` (ISO) to today, UTC,
    with ACTION_FIELDS: columns Date, Ticker, Open, High, Low, Close,
    Volume, Adj Close, Dividends, Stock Splits. A row may have no price and
    only an event (a dividend detached on a day without a quote)."""
    today = datetime.now(timezone.utc).date()
    cached = _cache.get(today.isoformat())
    if cached is None or cached[0] > start:
        first = min(start, (today - timedelta(days=LOOKBACK_DAYS)).isoformat())
        tickers = universe()
        logger.info("Fetching %s tickers with their dividends and splits from %s", len(tickers), first)
        frame = download_daily_ohlcv(tickers, first, (today + timedelta(days=1)).isoformat(), actions=True)
        if frame.empty:
            return frame  # not kept: the next source of the batch asks again
        _cache.clear()
        cached = _cache[today.isoformat()] = (first, frame)
    frame = cached[1]
    return frame[frame["Date"] >= date.fromisoformat(start)].reset_index(drop=True)
