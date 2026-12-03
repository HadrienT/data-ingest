"""Shared yfinance download logic for every daily-OHLCV source.

Leading underscore so the registry's auto-discovery (data_ingest.registry)
skips this module -- it has nothing that is itself a Source.

Two conventions hold for every row it returns:

- **Prices are not adjusted for dividends** (`auto_adjust=False`, Yahoo's
  "Close"). yfinance 1.x adjusts by default, as of the download date: a
  routine run that rewrites the last few days would then store rows adjusted
  at different dates, and the return across an ex-date would be wrong. Yahoo
  still restates its whole history after a split, which a routine run does
  not: a split calls for a `--full` run.
- **A missing quote is a missing row.** yfinance pads a multi-ticker frame
  with NaN rows: a weekend for every ticker downloaded next to a crypto
  pair, a day one ticker failed. Stored, such a row would overwrite a good
  quote with NULL on the next upsert.

Yahoo is asked as little as it can be, and again only for what failed:
`retry` is the one retry loop of every yfinance source, and
`download_daily_ohlcv` asks a second time for the tickers a rate limit left
empty inside an otherwise successful download.
"""

from __future__ import annotations

import logging
import time
from typing import Callable, Iterable, List, Optional, TypeVar

import pandas as pd
import yfinance as yf

logger = logging.getLogger("data_ingest.yfinance_common")

CHUNK_SIZE = 100
MAX_RETRIES = 3
RETRY_BACKOFF_SECONDS = 1.5
#: Yahoo rate-limits a burst of a few hundred symbols: some come back empty
#: inside an otherwise successful chunk, which the chunk's own retry does
#: not see. Those are asked again, after a pause, this many times, with a
#: single attempt each: most of what is still missing then is a ticker
#: delisted since it entered the universe (the S&P 500 keeps those that
#: left for two years), which no retry brings back.
MISSING_PASSES = 1
MISSING_PAUSE_SECONDS = 30.0

T = TypeVar("T")


def retry(
    call: Callable[[], T],
    what: str,
    attempts: int = MAX_RETRIES,
    backoff: float = RETRY_BACKOFF_SECONDS,
    failed: Callable[[T], bool] = lambda result: False,
) -> Optional[T]:
    """`call()`, tried up to `attempts` times, waiting `backoff` × the attempt
    between two of them (never after the last). An exception, or a result
    `failed` says is one, is a failed attempt: yfinance often reports an
    error as an empty frame rather than raising. Returns None when every
    attempt failed, after logging it once as an error."""
    problem: object = None
    for attempt in range(1, attempts + 1):
        try:
            result = call()
            if not failed(result):
                return result
            problem = "empty response"
        except Exception as exc:  # yfinance raises a mix of exception types
            problem = exc
        logger.warning("%s: attempt %d of %d failed: %s", what, attempt, attempts, problem)
        if attempt < attempts:
            time.sleep(backoff * attempt)
    logger.error("%s: giving up after %d attempts: %s", what, attempts, problem)
    return None


#: yfinance's capitalised names -- callers rename/select from these.
RAW_FIELDS = ["Date", "Ticker", "Open", "High", "Low", "Close", "Volume"]
#: What `actions=True` adds: the dividend and the split ratio of the day (0
#: when there is none), and the close adjusted for both as of today.
ACTION_FIELDS = ["Adj Close", "Dividends", "Stock Splits"]


def download_daily_ohlcv(
    tickers: List[str], start: str, end: str, actions: bool = False, pause: float = MISSING_PAUSE_SECONDS
) -> pd.DataFrame:
    """Daily OHLCV for every ticker, columns named per RAW_FIELDS, plus
    ACTION_FIELDS when `actions` is set.

    Downloads in chunks of CHUNK_SIZE tickers (yfinance's multi-ticker request
    gets unreliable well beyond that), retrying each chunk on failure. One
    chunk failing after every retry does not take the others with it -- it is
    simply missing from the result, same as a holiday with nothing published.
    A (date, ticker) without a single price is left out as well.

    The tickers that came back without a row are then asked again, after
    `pause` seconds, up to MISSING_PASSES times: a rate limit empties some of
    a chunk without failing it. Not when every ticker is missing, which is an
    outage or a holiday everywhere, nothing a second request would change.
    """
    frames = [_download_all(tickers, start, end, actions, MAX_RETRIES)]
    got = set(frames[0]["Ticker"]) if not frames[0].empty else set()
    missing = [t for t in tickers if t not in got]
    for attempt in range(1, MISSING_PASSES + 1):
        if not missing or len(missing) == len(tickers):
            break
        logger.info("Asking again for %d tickers without data (pass %d): %s", len(missing), attempt, missing)
        time.sleep(pause)
        again = _download_all(missing, start, end, actions, 1)
        if not again.empty:
            frames.append(again)
            got |= set(again["Ticker"])
        missing = [t for t in missing if t not in got]
    if missing and len(missing) < len(tickers):
        # On a routine run, a local holiday or a ticker delisted since it
        # entered the universe; on a backfill, a ticker to look at.
        logger.warning("No data for %d tickers: %s", len(missing), missing)
    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame()
    data = pd.concat(frames, ignore_index=True)
    return data.dropna(subset=["Date", "Ticker"]).drop_duplicates(subset=["Date", "Ticker"], keep="last")


def _download_all(tickers: List[str], start: str, end: str, actions: bool, attempts: int) -> pd.DataFrame:
    frames = []
    for batch in _chunked(tickers, CHUNK_SIZE):
        normalized = _normalize(_download_chunk(batch, start, end, actions, attempts), batch, actions)
        if not normalized.empty:
            frames.append(normalized)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _chunked(items: Iterable[str], size: int) -> Iterable[List[str]]:
    batch: List[str] = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def _download_chunk(
    tickers: List[str], start: str, end: str, actions: bool = False, attempts: int = MAX_RETRIES
) -> pd.DataFrame:
    data = retry(
        lambda: yf.download(
            tickers=" ".join(tickers),
            start=start,
            end=end,
            interval="1d",
            group_by="ticker",
            threads=True,
            auto_adjust=False,
            actions=actions,
            progress=False,
        ),
        f"download of {len(tickers)} tickers ({tickers[0]}...) from {start}",
        attempts=attempts,
        failed=lambda frame: frame is None or frame.empty,
    )
    return data if data is not None else pd.DataFrame()


def _normalize(df: pd.DataFrame, tickers: List[str], actions: bool = False) -> pd.DataFrame:
    if df.empty:
        return df
    if isinstance(df.columns, pd.MultiIndex):
        data = df.stack(level=0, future_stack=True).reset_index()
    else:
        data = df.reset_index().copy()
        data["Ticker"] = tickers[0] if tickers else "UNKNOWN"

    wanted = RAW_FIELDS + ACTION_FIELDS if actions else RAW_FIELDS
    data = data[[c for c in wanted if c in data.columns]]
    data["Date"] = pd.to_datetime(data["Date"]).dt.date
    for col in data.columns.difference(["Date", "Ticker"]):
        data[col] = pd.to_numeric(data[col], errors="coerce")
    # A day is kept when it has a price, or an event: a dividend can be
    # detached on a day the ticker did not trade.
    prices = [c for c in ("Open", "High", "Low", "Close") if c in data.columns]
    quoted = data[prices].notna().any(axis=1)
    for col in ("Dividends", "Stock Splits"):
        if col in data.columns:
            data[col] = data[col].fillna(0.0)
            quoted |= data[col] != 0
    data = data[quoted].copy()
    if "Volume" in data.columns:
        data["Volume"] = data["Volume"].fillna(0).astype("int64")
    return data
