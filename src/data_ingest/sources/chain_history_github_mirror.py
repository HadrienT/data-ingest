"""SPY, QQQ and IWM end-of-day option chains, 2008-2025, from the GitHub
mirror of `options-dataset-hist`, into `options.chain_history` (source
`github-mirror`).

**Origin.** `github.com/anahatsingh-ui/options-dataset-hist`, a mirror of
Philipp D. Dubach's `options-dataset-hist` (offline since 2026), downloaded
on 2026-12-11 into `<OPTIONS_DATASET_HIST_DIR>` (default
`~/data/options-dataset-hist`, see its PROVENANCE.md): one Parquet file per
underlying and year, `<sym>/options_<year>.parquet`, and the underlying's
daily bars, `<sym>/underlying_prices.parquet`. Its columns are those of
Alpha Vantage's `HISTORICAL_OPTIONS`: very likely Alpha Vantage's data.

**Method.** One unit per (file, month), so that a write stays a month of
rows; the origin is the file's name, its SHA-256 and the month. The root is
the OCC contract symbol's (always the ticker in this dataset).
`underlying_price` is the underlying's `close` that day (not the adjusted
close). The README dates the snapshot at the 16:00 close; the files give no
time, so `quote_time` is NULL. `mark`, the vendor's implied volatility and
Greeks are not stored: the IVs are flat per expiry and unusable
(PROVENANCE.md), `options-chain-iv` recomputes them.

**Licence.** The repository says MIT, which cannot cover data its author did
not own. Used under this repository's rule: personal, internal use, never
redistributed (docs/sources.md, "Terms of use").

**What can be wrong.**
- Sessions missing (PROVENANCE.md lists them, 4 for SPY, 6 for QQQ, 9 for
  IWM): no row those days; the acceptance check lists them.
- 2024-01-15 (Martin Luther King Day) has two SPY rows: dropped with any row
  dated outside an NYSE session (logged).
- A few crossed quotes (at most 0.06 % of a year's rows): stored as given.
- No time stamp: the quotes are said to be the close's, unverified.

Run by hand: `ingest run chain-history-github-mirror --full`.
"""

from __future__ import annotations

import hashlib
import os
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Iterator

import pandas as pd

from ._chain_history import ChainHistoryLoader, Unit, ticker_of

TICKERS = ("spy", "qqq", "iwm")
_FILE = re.compile(r"^options_(?P<year>\d{4})\.parquet$")
_CONTRACT = re.compile(r"^(?P<root>.+?)\d{6}[CP]\d{8}$")
_COLUMNS = ["contract_id", "symbol", "expiration", "strike", "type", "last", "bid", "bid_size", "ask",
            "ask_size", "volume", "open_interest", "date"]


def mirror_dir() -> Path:
    return Path(os.getenv("OPTIONS_DATASET_HIST_DIR") or Path.home() / "data" / "options-dataset-hist")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def parse_mirror(options: pd.DataFrame, underlying: pd.DataFrame) -> pd.DataFrame:
    """Rows of an options Parquet file in the table's columns, with the
    underlying's close of the same day (`underlying` has date and close)."""
    if options.empty:
        return pd.DataFrame()
    roots = options["contract_id"].str.extract(_CONTRACT)["root"].fillna(options["symbol"])
    option_type = options["type"].str.lower()
    if not option_type.isin(["call", "put"]).all():
        raise ValueError(f"github-mirror: unknown option types {sorted(option_type.unique())}")
    day = pd.to_datetime(options["date"]).dt.date
    closes = dict(zip(pd.to_datetime(underlying["date"]).dt.date, underlying["close"].astype(float)))
    return pd.DataFrame({
        "date": day,
        "ticker": roots.map(ticker_of),
        "expiry": pd.to_datetime(options["expiration"]).dt.date,
        "root": roots,
        "option_type": option_type,
        "strike": options["strike"].astype(float),
        "bid": options["bid"].astype(float),
        "ask": options["ask"].astype(float),
        "bid_size": pd.to_numeric(options["bid_size"], errors="coerce").astype("Int64"),
        "ask_size": pd.to_numeric(options["ask_size"], errors="coerce").astype("Int64"),
        "last_price": options["last"].astype(float),
        "volume": pd.to_numeric(options["volume"], errors="coerce").astype("Int64"),
        "open_interest": pd.to_numeric(options["open_interest"], errors="coerce").astype("Int64"),
        "underlying_price": day.map(closes),
        "quote_time": None,
        "last_trade_date": None,
    })


class ChainHistoryGitHubMirror(ChainHistoryLoader):
    name = "chain-history-github-mirror"
    description = "SPY/QQQ/IWM end-of-day option chains 2008-2025, GitHub mirror (manual, into options.chain_history)"
    history_source = "github-mirror"

    def __init__(self, directory: Path | None = None) -> None:
        super().__init__()
        self._directory = directory

    @property
    def directory(self) -> Path:
        return self._directory or mirror_dir()

    def units(self) -> Iterator[Unit]:
        if not self.directory.is_dir():
            raise FileNotFoundError(f"{self.directory} does not exist: set OPTIONS_DATASET_HIST_DIR")
        for ticker in TICKERS:
            folder = self.directory / ticker
            files = sorted(p for p in folder.glob("options_*.parquet") if _FILE.match(p.name))
            if not files:
                continue
            read_year = lru_cache(maxsize=1)(lambda path, folder=folder: self._year(path, folder))
            for path in files:
                year = int(_FILE.match(path.name)["year"])
                digest = _sha256(path)[:16]
                for month in range(1, 13):
                    first = date(year, month, 1)
                    last = (pd.Timestamp(first) + pd.offsets.MonthEnd(0)).date()
                    yield Unit(
                        origin=self.versioned(f"{ticker}/{path.name}@{digest}#{year}-{month:02d}"),
                        first=first,
                        last=last,
                        read=lambda path=path, first=first, last=last, read_year=read_year: _month(
                            read_year(path), first, last),
                    )

    @staticmethod
    def _year(path: Path, folder: Path) -> pd.DataFrame:
        options = pd.read_parquet(path, columns=_COLUMNS)
        underlying = pd.read_parquet(folder / "underlying_prices.parquet", columns=["date", "close"])
        return parse_mirror(options, underlying)


def _month(rows: pd.DataFrame, first: date, last: date) -> pd.DataFrame:
    if rows.empty:
        return rows
    return rows[(rows["date"] >= first) & (rows["date"] <= last)]
