"""The option chain history table, `options.chain_history`, and what its
loaders share.

One table for the end-of-day option chains of several sources (#51): the
ThetaData end-of-day files, OptionsDX's archives and the GitHub mirror of
`options-dataset-hist`, each written by a source of its own
(`chain_history_*.py`), and from #62 the daily ThetaData capture. A row is
one quote of one contract on one session, from one source.

**Identity.** The contract is identified as in `options.chain_snapshot`:
(date, ticker, expiry, root, option_type, strike), with the same
conventions (`^SPX` with the roots SPX and SPXW, `^XSP` with XSP, an ETF's
root its ticker, `option_type` "call" or "put"), so that `options-chain-iv`
can read either table. The **source is part of the key**: where two sources
cover the same day, both are kept, and choosing between them is the
consumer's decision.

**Layout.** One long table rather than a table per source: the consumers
read "one source's chain of one ticker on one day", and comparing sources is
a join on the same key. The primary key starts with (source, date, ticker),
which serves that read, the snapshot write (one (source, date, ticker) is
replaced as a whole) and `MAX(date) WHERE source = ...` (dataset coverage)
without a second index. It is a separate table from `chain_snapshot`, whose
contract (load registry, checksums) quant-modeling already reads.

**Columns.** What every source gives that a backtest or the implied vols
need, NULL where a source does not give it: bid, ask and their sizes, the
last trade price and its time, the day's volume, the open interest, the
underlying's price at the snapshot and the time the quotes were taken.
Vendor implied vols and Greeks are not stored: `options-chain-iv`
recomputes them, one method across sources. A price is stored as the source
gives it: a zero bid stays a zero bid (no bid), a missing value is NULL.

**`date`** is the session the quotes are from, and every row is of an NYSE
session: a source's rows dated another day are dropped by its loader and
counted in the log.

**Load registry.** `options.chain_history_loads` has one row per stored
(source, date, ticker): where it was read from (`origin`: the file, its
fingerprint and the loader's version), how many rows are stored (counted by
Postgres) and when. It is written in the same transaction as the rows, so a
load stopped half way resumes where it stopped: a loader skips every unit
(a file, or a month of one) whose origin is already registered, and a
changed file, or a new `LOADER_VERSION`, is read again.

**Files.** `OPTION_STORE` says whether the rows go to this table, to Parquet
files, or to both (`options/option_store.py`). The registry stays in Postgres
and is what says how far each source goes and how many rows it has.
"""

from __future__ import annotations

import abc
import logging
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from typing import Callable, Dict, Iterator, List, Optional, Sequence

import pandas as pd
import pandas_market_calendars as market_calendars
import psycopg
import pyarrow as pa
import pyarrow.compute as pc
from psycopg import sql

from ..core.source import Source, Window
from ..core.spec import Column, Dataset, TableSpec, WriteMode
from ..options import option_store, strikes

logger = logging.getLogger("data_ingest.chain_history")

SCHEMA = "options"
TABLE_NAME = "chain_history"
LOADS_TABLE = "chain_history_loads"

TABLE = TableSpec(
    schema=SCHEMA,
    name=TABLE_NAME,
    columns=(
        Column("source", "TEXT", nullable=False),  # thetadata | optionsdx | github-mirror
        Column("date", "DATE", nullable=False),  # the NYSE session the quotes are from
        Column("ticker", "TEXT", nullable=False),  # ^SPX, ^XSP, SPY... as in chain_snapshot
        Column("expiry", "DATE", nullable=False),
        Column("root", "TEXT", nullable=False),  # SPX, SPXW, XSP, SPY...
        Column("option_type", "TEXT", nullable=False),  # call | put
        Column("strike", "DOUBLE PRECISION", nullable=False),
        Column("bid", "DOUBLE PRECISION"),
        Column("ask", "DOUBLE PRECISION"),
        Column("bid_size", "INTEGER"),
        Column("ask_size", "INTEGER"),
        Column("last_price", "DOUBLE PRECISION"),
        Column("volume", "BIGINT"),
        Column("open_interest", "BIGINT"),
        Column("underlying_price", "DOUBLE PRECISION"),
        Column("quote_time", "TIMESTAMPTZ"),  # when the source took the quotes, NULL if it does not say
        Column("last_trade_date", "TIMESTAMPTZ"),  # the contract's last trade, when the source gives it
    ),
    primary_key=("source", "date", "ticker", "expiry", "root", "option_type", "strike"),
    snapshot_key=("source", "date", "ticker"),
)

#: Option root -> the ticker it is stored under, where they differ (the
#: index options, as in options.chain_snapshot). Any other root is its own
#: ticker.
INDEX_TICKERS = {"SPX": "^SPX", "SPXW": "^SPX", "XSP": "^XSP"}

_NYSE = market_calendars.get_calendar("NYSE")


def ticker_of(root: str) -> str:
    return INDEX_TICKERS.get(root, root)


@lru_cache(maxsize=None)
def _sessions(first_year: int, last_year: int) -> frozenset:
    days = _NYSE.valid_days(f"{first_year}-01-01", f"{last_year}-12-31")
    return frozenset(d.date() for d in days)


def nyse_sessions(first: date, last: date) -> List[date]:
    """The NYSE sessions from `first` to `last`, both included."""
    return sorted(d for d in _sessions(first.year, last.year) if first <= d <= last)


def is_session(day: date) -> bool:
    return day in _sessions(day.year, day.year)


# ------------------------------------------------------------------ units


@dataclass(frozen=True)
class Unit:
    """What a loader reads in one go and writes in one transaction: a file,
    or a month of a larger one. `origin` names it with its fingerprint, so a
    unit already loaded is recognised and skipped."""

    origin: str
    first: date
    last: date
    read: Callable[[], pd.DataFrame]


def finish(frame: pd.DataFrame, source: str, origin: str) -> pd.DataFrame:
    """A loader's rows in the table's shape: the source set, the rows of a
    day that is not an NYSE session dropped (logged), and a duplicate key
    refused, since it would mean two quotes for one contract. A strike off
    the listed grid (options/strikes.py, #124) is stored as the source gives
    it and logged: `options-chain-history-iv` flags its quotes."""
    if frame.empty:
        return pd.DataFrame(columns=TABLE.column_names)
    frame = frame.copy()
    frame["source"] = source
    for column in TABLE.column_names:
        if column not in frame:
            frame[column] = None
    sessions = frame["date"].map(is_session)
    if not sessions.all():
        dropped = frame.loc[~sessions, "date"].value_counts().sort_index()
        logger.warning("%s %s: %d rows dated outside an NYSE session dropped (%s)", source, origin,
                       int((~sessions).sum()), ", ".join(f"{d}: {n}" for d, n in dropped.items()))
        frame = frame[sessions]
    key = list(TABLE.primary_key)
    duplicated = frame.duplicated(key, keep=False)
    if duplicated.any():
        sample = frame.loc[duplicated, key].head(3).to_dict("records")
        raise ValueError(f"{source} {origin}: {int(duplicated.sum())} rows share a key, e.g. {sample}")
    off_grid = strikes.off_grid_rows(frame)
    if off_grid.any():
        counts = frame[off_grid].groupby(["date", "root"]).size()
        logger.warning("%s %s: %d rows with a strike off the listed grid, stored as given (%s)", source, origin,
                       int(off_grid.sum()), ", ".join(f"{d} {root}: {n}" for (d, root), n in counts.items()))
    return frame[TABLE.column_names].reset_index(drop=True)


# ----------------------------------------------------------------- loaders


class ChainHistoryLoader(Source):
    """A source that loads one dataset into `options.chain_history`.

    Not scheduled (`schedule = None`): it reads files on the host, which the
    Airflow containers do not mount, and is run by hand, `ingest run <name>
    --full`. A routine (not full) run loads the units that overlap its
    window. Either way, a unit whose origin is registered is skipped."""

    write_mode = WriteMode.SNAPSHOT
    table = TABLE
    schedule = None
    lookback_days = 5

    load_registry = LOADS_TABLE

    #: The value of the `source` column.
    history_source: str
    #: Bumped when a change of the loader changes the stored rows: every
    #: unit's origin changes with it, so the next run reads everything again.
    loader_version: int = 1

    def __init__(self) -> None:
        self._origin: Optional[str] = None

    @property
    def coverage(self) -> Sequence[Dataset]:  # type: ignore[override]
        return (Dataset(self.name, "date", (("source", self.history_source),)),)

    def fetch(self, window: Window) -> pd.DataFrame:
        raise TypeError(f"{self.name} loads its files a unit at a time: run it through frames(db, window)")

    @abc.abstractmethod
    def units(self) -> Iterator[Unit]:
        """Every unit of the dataset, in date order."""

    def versioned(self, origin: str) -> str:
        return f"v{self.loader_version}:{origin}"

    def ensure_companions(self, conn: psycopg.Connection) -> None:
        conn.execute(
            sql.SQL(
                "CREATE TABLE IF NOT EXISTS {} (\n"
                "    source TEXT NOT NULL,\n"
                "    date DATE NOT NULL,\n"
                "    ticker TEXT NOT NULL,\n"
                "    origin TEXT NOT NULL,\n"
                "    row_count INTEGER NOT NULL,\n"
                "    loaded_at TIMESTAMPTZ NOT NULL,\n"
                "    PRIMARY KEY (source, date, ticker)\n"
                ")"
            ).format(_qualified(self.table.schema, LOADS_TABLE))
        )

    def loaded_origins(self, db) -> set:
        with db.connect() as conn:
            if conn.execute("SELECT to_regclass(%s)", (f"{self.table.schema}.{LOADS_TABLE}",)).fetchone()[0] is None:
                return set()
            rows = conn.execute(
                sql.SQL("SELECT DISTINCT origin FROM {} WHERE source = %s").format(_qualified(self.table.schema, LOADS_TABLE)),
                (self.history_source,),
            ).fetchall()
        return {r[0] for r in rows}

    def stored_bounds(self, db) -> Optional[tuple]:
        """The first and last session of `history_source` in the load registry."""
        with db.connect() as conn:
            if conn.execute("SELECT to_regclass(%s)", (f"{self.table.schema}.{LOADS_TABLE}",)).fetchone()[0] is None:
                return None
            return conn.execute(
                sql.SQL("SELECT min(date), max(date) FROM {} WHERE source = %s").format(
                    _qualified(self.table.schema, LOADS_TABLE)),
                (self.history_source,),
            ).fetchone()

    def stored_rows(self, db) -> Optional[int]:
        """The rows of `history_source`, summed from the load registry
        (written with the rows, so it does not drift from them)."""
        with db.connect() as conn:
            if conn.execute("SELECT to_regclass(%s)", (f"{self.table.schema}.{LOADS_TABLE}",)).fetchone()[0] is None:
                return None
            return conn.execute(
                sql.SQL("SELECT COALESCE(SUM(row_count), 0)::bigint FROM {} WHERE source = %s").format(
                    _qualified(self.table.schema, LOADS_TABLE)),
                (self.history_source,),
            ).fetchone()[0]

    def frames(self, db, window: Window) -> Iterator[pd.DataFrame]:
        loaded = self.loaded_origins(db)
        start, end = window.start or date.min, window.end or date.max
        read = skipped = empty = 0
        for unit in self.units():
            if not window.full and (unit.last < start or unit.first > end):
                continue
            if unit.origin in loaded:
                skipped += 1
                continue
            frame = finish(unit.read(), self.history_source, unit.origin)
            read += 1
            if frame.empty:
                empty += 1
                logger.info("%s: %s has no row", self.name, unit.origin)
                continue
            self._origin = unit.origin
            logger.info("%s: %s, %d rows, %d day(s)", self.name, unit.origin, len(frame), frame["date"].nunique())
            yield frame
        self._origin = None
        logger.info("%s: %d unit(s) read (%d empty), %d already loaded and skipped", self.name, read, empty, skipped)

    def run(self, db, window: Window) -> Optional[int]:
        """The runner writes the tables. With files to write too, or alone,
        each unit is written here: its files' locks are held until its
        transaction is committed (`options/option_store.py`)."""
        store = option_store.store()
        with db.connect() as conn:
            option_store.require_tables(conn, self.table.name, LOADS_TABLE, self.table.schema)
        if not store.writes_files:
            return None
        written = 0
        ready = False
        for frame in self.frames(db, window):
            if frame.empty:
                continue
            if not ready:
                if store.writes_tables:
                    db.ensure_table(self.table, self.write_mode, companions=self.ensure_companions)
                else:
                    with db.connect() as conn:
                        conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.table.schema)))
                        self.ensure_companions(conn)
                ready = True
            sessions = [(t, d) for d, t in frame[["date", "ticker"]].drop_duplicates().itertuples(index=False)]
            with option_store.locked(option_store.root(),
                                     option_store.parts_of(self.table.name, self.history_source, sessions)):
                if store.writes_tables:
                    written += db.write(self.table, frame, self.write_mode, after_write=self._after_write_both)
                else:
                    with db.connect() as conn, conn.cursor() as cur:
                        self._write_files(cur, frame, record_counts)
                    written += len(frame)
        return written

    def _after_write_both(self, cur: psycopg.Cursor, frame: pd.DataFrame) -> None:
        self._write_files(cur, frame, record_loads)

    def _write_files(self, cur: psycopg.Cursor, frame: pd.DataFrame, record) -> None:
        """Registers the frame's sessions, then writes them in their files,
        the last thing before the commit."""
        rows = option_store.to_arrow(self.table, frame)
        counts = frame.groupby(["date", "ticker"], sort=True).size()
        days, tickers = ([k[i] for k in counts.index] for i in (0, 1))
        registered = {(ticker, day): (count, loaded) for day, ticker, count, loaded in record(
            cur, self.table, self.history_source, days, tickers, self._origin or "",
            *(([int(n) for n in counts],) if record is record_counts else ()))}
        changes = {}
        for (day, ticker), count in counts.items():
            stored, loaded = registered[ticker, day]
            if stored != count:
                raise option_store.Mismatch(f"{self.name} {day} {ticker}: {count} rows, {stored} in the table")
            changes[ticker, day] = (rows.filter((pc.field("date") == pa.scalar(day)) & (pc.field("ticker") == ticker)), loaded)
        option_store.replace_sessions(self.table.name, self.history_source, changes)

    def after_write(self, cur: psycopg.Cursor, frame: pd.DataFrame) -> None:
        pairs = frame[["date", "ticker"]].drop_duplicates()
        record_loads(cur, self.table, self.history_source, list(pairs["date"]), list(pairs["ticker"]), self._origin or "")


def _qualified(schema: str, name: str) -> sql.Composed:
    return sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(name))


_RETURNING = "RETURNING date, ticker, row_count, (extract(epoch FROM loaded_at) * 1000000)::bigint"


def record_loads(cur: psycopg.Cursor, table: TableSpec, source: str, dates: list, tickers: list,
                 origin: str) -> List[tuple]:
    """Upserts the registry rows of (date, ticker) pairs of `source`, from
    the rows `table` holds now. Returns (date, ticker, row_count, loaded_at in
    microseconds) of each."""
    cur.execute(
        sql.SQL(
            "INSERT INTO {loads} (source, date, ticker, origin, row_count, loaded_at) "
            "SELECT c.source, c.date, c.ticker, %(origin)s, count(*), now() FROM {chain} c "
            "JOIN unnest(%(dates)s::date[], %(tickers)s::text[]) AS t(date, ticker) "
            "ON c.date = t.date AND c.ticker = t.ticker "
            "WHERE c.source = %(source)s GROUP BY c.source, c.date, c.ticker "
            "ON CONFLICT (source, date, ticker) DO UPDATE SET origin = EXCLUDED.origin, "
            "row_count = EXCLUDED.row_count, loaded_at = EXCLUDED.loaded_at " + _RETURNING
        ).format(loads=_qualified(table.schema, LOADS_TABLE), chain=_qualified(table.schema, table.name)),
        {"origin": origin, "dates": dates, "tickers": tickers, "source": source},
    )
    return cur.fetchall()


def record_counts(cur: psycopg.Cursor, table: TableSpec, source: str, dates: list, tickers: list,
                  origin: str, counts: List[int]) -> List[tuple]:
    """`record_loads` for rows that go to the files alone, counted by the caller."""
    cur.execute(
        sql.SQL(
            "INSERT INTO {loads} (source, date, ticker, origin, row_count, loaded_at) "
            "SELECT %(source)s, t.date, t.ticker, %(origin)s, t.rows, now() "
            "FROM unnest(%(dates)s::date[], %(tickers)s::text[], %(counts)s::int[]) AS t(date, ticker, rows) "
            "ON CONFLICT (source, date, ticker) DO UPDATE SET origin = EXCLUDED.origin, "
            "row_count = EXCLUDED.row_count, loaded_at = EXCLUDED.loaded_at " + _RETURNING
        ).format(loads=_qualified(table.schema, LOADS_TABLE)),
        {"origin": origin, "dates": dates, "tickers": tickers, "source": source, "counts": counts},
    )
    return cur.fetchall()


# --------------------------------------------------------------- ThetaData

#: ThetaData's end-of-day CSV columns, as the v3 API answers.
THETADATA_COLUMNS = (
    "symbol", "expiration", "strike", "right", "created", "last_trade", "open", "high", "low", "close",
    "volume", "count", "bid_size", "bid_exchange", "bid", "bid_condition", "ask_size", "ask_exchange", "ask",
    "ask_condition",
)
NEW_YORK = "America/New_York"


def parse_thetadata(text, day: date) -> pd.DataFrame:
    """One ThetaData end-of-day answer (CSV, a file-like or a path) for the
    session `day`, in the table's columns (`source` left to the caller).

    ThetaData builds its end-of-day report at 17:15 New York (OPRA publishes
    none): `created` is when, and the bid and ask are the last NBBO OPRA
    reported by then, so `quote_time` is `created`. `last_trade` is a
    midnight placeholder when the contract did not trade that day (`count`
    0): `last_trade_date` and `last_price` are then NULL. Times are New
    York's. No open interest and no underlying price in this report."""
    raw = pd.read_csv(text, dtype={"symbol": str, "right": str})
    missing = [c for c in THETADATA_COLUMNS if c not in raw.columns]
    if missing:
        raise ValueError(f"ThetaData end-of-day answer for {day} lacks the columns {missing}")
    if raw.empty:
        return pd.DataFrame(columns=TABLE.column_names)
    right = raw["right"].str.upper().map({"CALL": "call", "PUT": "put", "C": "call", "P": "put"})
    if right.isna().any():
        raise ValueError(f"ThetaData {day}: unknown right {sorted(raw.loc[right.isna(), 'right'].unique())}")
    traded = pd.to_numeric(raw["count"], errors="coerce").fillna(0) > 0
    created = pd.to_datetime(raw["created"]).dt.tz_localize(NEW_YORK).dt.tz_convert("UTC")
    last_trade = pd.to_datetime(raw["last_trade"]).dt.tz_localize(NEW_YORK).dt.tz_convert("UTC")
    out = pd.DataFrame({
        "date": day,
        "ticker": raw["symbol"].map(ticker_of),
        "expiry": pd.to_datetime(raw["expiration"]).dt.date,
        "root": raw["symbol"],
        "option_type": right,
        "strike": pd.to_numeric(raw["strike"]),
        "bid": pd.to_numeric(raw["bid"], errors="coerce"),
        "ask": pd.to_numeric(raw["ask"], errors="coerce"),
        "bid_size": pd.to_numeric(raw["bid_size"], errors="coerce").astype("Int64"),
        "ask_size": pd.to_numeric(raw["ask_size"], errors="coerce").astype("Int64"),
        "last_price": pd.to_numeric(raw["close"], errors="coerce").where(traded),
        "volume": pd.to_numeric(raw["volume"], errors="coerce").astype("Int64"),
        "open_interest": None,
        "underlying_price": None,
        "quote_time": created,
        "last_trade_date": last_trade.where(traded),
    })
    stamped = created.dt.tz_convert(NEW_YORK).dt.date
    if not (stamped == day).all():
        others = sorted(set(stamped[stamped != day]))
        raise ValueError(f"ThetaData answer for {day} has reports created on {others}")
    return out


def thetadata_frame(parts: Dict[str, object], day: date) -> pd.DataFrame:
    """The rows of several roots' answers of one session (SPX and SPXW are
    one ticker, ^SPX, and must be written together)."""
    frames = [parse_thetadata(text, day) for text in parts.values()]
    frames = [f for f in frames if not f.empty]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=TABLE.column_names)
