"""Implied vols, forwards and discounts of the option chain history (#51, part 2).

`options-chain-iv` computes the snapshot's chains; this source computes the
same quantities, by the same function (`options_chain_iv.compute`, the same
`METHOD_VERSION`), on the end-of-day chains of `options.chain_history`, for
the option-strategy backtests (quant-backtest B18, lots 3 and 4). One method
across sources: a vendor's own implied vols are not stored (docs/sources.md,
"The option chain history").

Scope (`SCOPE`, #51): ^SPX (roots SPX and SPXW), SPY, QQQ and IWM, and the
stock MSFT (ThetaData only, for covered calls), wherever a source has them: **OptionsDX** (2010-2023, 16:00 New York), **ThetaData**
(from 2023-06, the 17:15 report) and the **GitHub mirror** (ETFs only,
2008-2025). The mirror has no index options: its curve is the same session's
^SPX chain of ThetaData, else OptionsDX (`CURVE_SOURCES`), recorded in
`curve_input_source`; without either (2008-2009), FRED (maintainer,
2026-12-21).

Each `(source, date)` is computed apart, as its own day: where two sources
cover a day both are kept, and choosing between them is the consumer's
decision, as in `options.chain_history`. Per day, as in `options-chain-iv`:

1. the free parity fit of each (root, expiry), C - P = DF F - DF K;
2. the day's discount curve from the reliable free fits of that chain,
   falling back to FRED (every quote then flagged `rate_fallback`): a
   historical chain is the index's own, so there is no other session chain
   to borrow from;
3. each expiry refitted at the curve's DF, F alone from its parity;
4. per quote, the OTM side, both sides within |ln K/F| < 0.02, Black-76
   inverted by Let's Be Rational.

What differs from the snapshot:

- **Times.** `ttm` is counted from the 16:00 close of the session, as in the
  snapshot, whatever the source's quote time: a discount factor is a slope
  in the strike and the forward is the chain's own, so the quarter of an hour
  between the close and ThetaData's last NBBO only enters through `ttm`
  (2.9e-5 years).
- **Roots.** OptionsDX's ambiguous root `SPX/SPXW` (docs/sources.md) has no
  known settlement: its expiries are rejected, `unknown_root`, as an unknown
  root of the snapshot is.
- **Staleness.** The history stores no previous quote of the same contract
  in a comparable form, so the `stale` flag is never set here.
- **Spot.** The `spot_mismatch` check reads ^GSPC's close of the session in
  `prices.sp500_daily`, as for the snapshot (an index level is not
  adjusted). A session that fails it is **kept**, every ^SPX quote flagged
  `spot_mismatch` (#113), and the gap of every ^SPX session is stored in
  basis points (`chain_history_iv_loads.spot_gap_bp`). An ETF's spot is its close as quoted, from `prices.raw_daily`:
  `prices.sp500_daily` is adjusted for the dividends paid since it was read.
- **Dividends.** The American forwards carry the cash dividends known at the
  session (`_dividend_history` reads no later ex-date, #87), projected as for
  the snapshot; their schedule is in `chain_history_iv_dividends`.

Tables, in `options`: `chain_history_iv` (the columns of `chain_iv` plus
`source`), `chain_history_iv_expiries`, `chain_history_iv_dividends` and
`chain_history_iv_loads`, every
key led by `source`. A load row says which `chain_history_loads` load it was
computed from (`input_loaded_at`), so a reloaded chain is recomputed.

The quotes go to that table, to Parquet files or to both, and the chains are
read from where `OPTION_STORE` says (`options/option_store.py`). The three
companions stay in Postgres.

Runs: manual (`schedule = None`). `ingest run options-chain-history-iv
--since A --until B` computes the days of [A, B] not yet computed, computed
by another method version, or whose chain was reloaded since; `--full`
recomputes every day of the history. A stopped backfill resumes where it
stopped. A day due only because the method of the European chains changed
recomputes ^SPX alone: the ETFs' rows keep their version and their numbers
(`options_chain_iv.method_version`).
"""

from __future__ import annotations

import logging
import multiprocessing
import os
import threading
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
import psycopg
import pyarrow as pa
import pyarrow.compute as pc
from psycopg import sql

from ..config import LOG_FORMAT
from ..core import binary_copy
from ..core.database import Database
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode
from ..options import option_store
from . import options_chain_iv as iv

logger = logging.getLogger("data_ingest.options_chain_history_iv")

#: The sources of `options.chain_history` computed, and their tickers (#51):
#: every ticker each source has but ^XSP.
SCOPE: Dict[str, Tuple[str, ...]] = {
    "optionsdx": ("^SPX", "SPY", "QQQ"),
    "thetadata": ("^SPX", "SPY", "QQQ", "IWM", "MSFT"),
    "github-mirror": ("SPY", "QQQ", "IWM"),
}
#: Where a source without index options takes the day's discount curve: the
#: same session's ^SPX chain of another source, ThetaData first (its parity
#: is the tighter, docs/sources.md), then OptionsDX. Without either (the
#: mirror's 2008-2009), FRED, and every quote is flagged `rate_fallback`.
CURVE_SOURCES = ("thetadata", "optionsdx")

INPUT_TABLE, INPUT_LOADS_TABLE = iv.HISTORY_TABLE, iv.HISTORY_LOADS_TABLE
EXPIRIES_TABLE = "chain_history_iv_expiries"
LOADS_TABLE = "chain_history_iv_loads"
DIVIDENDS_TABLE = "chain_history_iv_dividends"

SOURCE_COLUMN = Column("source", "TEXT", nullable=False)
EXPIRY_COLUMNS = (SOURCE_COLUMN, *iv.EXPIRY_COLUMNS)
EXPIRY_KEY = ("source", *iv.EXPIRY_KEY)
DIVIDEND_COLUMNS = (SOURCE_COLUMN, *iv.DIVIDEND_COLUMNS)
DIVIDEND_KEY = ("source", *iv.DIVIDEND_KEY)
LOAD_COLUMNS = (
    SOURCE_COLUMN,
    Column("ticker", "TEXT", nullable=False),
    Column("date", "DATE", nullable=False),
    Column("loaded_at", "TIMESTAMPTZ", nullable=False),
    #: The `chain_history_loads.loaded_at` of the chain this was computed from.
    Column("input_loaded_at", "TIMESTAMPTZ", nullable=False),
    Column("row_count", "INTEGER", nullable=False),
    Column("checksum", "TEXT"),
    Column("method_version", "INTEGER", nullable=False),
    Column("valuation_time", "TIMESTAMPTZ"),
    Column("curve_source", "TEXT"),
    Column("curve_date", "DATE"),
    Column("spot_date", "DATE"),
    #: ^SPX: the median of ln(F DF / S) up to 30 days, in basis points, S the
    #: stored close. Beyond SPOT_CHECK_BP, the quotes are flagged SPOT_MISMATCH.
    Column("spot_gap_bp", "DOUBLE PRECISION"),
    #: The source whose ^SPX chain gave the curve: this one, another (the
    #: mirror's), or NULL on FRED's.
    Column("curve_input_source", "TEXT"),
    Column("dividend_date", "DATE"),
    Column("dividend_source", "TEXT"),
    Column("dividend_count", "INTEGER"),
)
LOAD_KEY = ("source", "ticker", "date")


#: What one worker computes: a source, a session and its tickers.
_Item = Tuple[str, date, Tuple[str, ...]]


class OptionsChainHistoryIV(Source):
    name = "options-chain-history-iv"
    description = "Implied vols, forwards and discounts of the option chain history, SPX first (manual, computed)"
    write_mode = WriteMode.SNAPSHOT
    schedule = None
    lookback_days = 0
    load_registry = LOADS_TABLE

    table = TableSpec(
        schema="options",
        name="chain_history_iv",
        columns=(SOURCE_COLUMN, *iv.OptionsChainIV.table.columns),
        primary_key=("source", *iv.OptionsChainIV.table.primary_key),
        indexes=(("source", "ticker", "date"),),
        snapshot_key=("source", "ticker", "date"),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        raise TypeError(f"{self.name} is computed from stored tables: run it through run(db, window)")

    def stored_rows(self, db) -> Optional[int]:
        with db.connect() as conn:
            if not iv._table_exists(conn, f"{self.table.schema}.{LOADS_TABLE}"):
                return None
            return conn.execute(sql.SQL("SELECT COALESCE(SUM(row_count), 0)::bigint FROM {}").format(
                self._qualified(LOADS_TABLE))).fetchone()[0]

    # ------------------------------------------------------------ tables

    def _qualified(self, name: str) -> sql.Composed:
        return sql.SQL("{}.{}").format(sql.Identifier(self.table.schema), sql.Identifier(name))

    def ensure_companions(self, conn: psycopg.Connection) -> None:
        for name, columns, key in ((EXPIRIES_TABLE, EXPIRY_COLUMNS, EXPIRY_KEY), (LOADS_TABLE, LOAD_COLUMNS, LOAD_KEY),
                                   (DIVIDENDS_TABLE, DIVIDEND_COLUMNS, DIVIDEND_KEY)):
            body = ",\n    ".join([c.ddl() for c in columns] + [f"PRIMARY KEY ({', '.join(key)})"])
            conn.execute(sql.SQL("CREATE TABLE IF NOT EXISTS {} (\n    " + body + "\n)").format(self._qualified(name)))
            for column in columns:
                if column.nullable:
                    conn.execute(sql.SQL("ALTER TABLE {} ADD COLUMN IF NOT EXISTS " + column.ddl()).format(
                        self._qualified(name)))

    def write_day(self, conn: psycopg.Connection, source: str, quotes: pd.DataFrame, pending: iv._Day,
                  inputs_loaded: Dict[str, object], curve_input: Optional[str],
                  changes: Optional[Dict[Tuple[str, date], option_store.Change]] = None) -> int:
        """Replaces what is stored of one (source, day) by its quotes, expiries,
        dividends and registry rows, in the caller's transaction. A ticker that
        kept no quote loses the rows and registry row an earlier run stored for
        it. Returns the quotes written.

        The quotes go straight to the table, not through the staging table of
        `Database.write`: they are one source and one day, so nothing has to
        be staged to know which rows they replace.

        With files to write (`changes` given), each session's rows are added to
        it for `option_store.replace_sessions`, None for a ticker that kept
        none; with files alone, the table is not touched."""
        to_table = option_store.store().writes_tables
        tickers = [load["ticker"] for load in pending.loads] + list(pending.unusable) + list(pending.withheld)
        kept = set(quotes["ticker"]) if "ticker" in quotes else set()
        with conn.cursor() as cur:
            if to_table:
                cur.execute(
                    sql.SQL("DELETE FROM {} WHERE source = %s AND date = %s AND ticker = ANY(%s)").format(
                        self._qualified(self.table.name)),
                    (source, pending.day, sorted(kept.union(tickers))),
                )
            empty = [t for t in tickers if t not in kept]
            if empty:
                cur.execute(
                    sql.SQL("DELETE FROM {} WHERE source = %s AND date = %s AND ticker = ANY(%s)").format(
                        self._qualified(LOADS_TABLE)),
                    (source, pending.day, empty),
                )
            if not quotes.empty and to_table:
                binary_copy.write(cur, self._qualified(self.table.name), self.table.columns, quotes.assign(source=source))
            self._write_companions(cur, source, pending, tickers)
            rows: Dict[str, pa.Table] = {}
            if changes is not None:
                changes.update({(ticker, pending.day): None for ticker in tickers})
                if not quotes.empty:
                    whole = option_store.to_arrow(self.table, quotes.assign(source=source))
                    rows = {t: whole.filter(pc.field("ticker") == t) for t in sorted(kept)}
            for ticker, count, loaded in self._record_loads(cur, source, pending, inputs_loaded, curve_input,
                                                            None if to_table else rows):
                if changes is None or ticker not in rows:
                    continue
                if rows[ticker].num_rows != count:
                    raise option_store.Mismatch(f"{self.name} {source} {pending.day} {ticker}: "
                                                f"{rows[ticker].num_rows} rows, {count} in the table")
                changes[ticker, pending.day] = (rows[ticker], loaded)
        return len(quotes)

    def _write_companions(self, cur: psycopg.Cursor, source: str, pending: iv._Day, tickers: List[str]) -> None:
        for name, columns, rows in ((EXPIRIES_TABLE, EXPIRY_COLUMNS, pending.expiries),
                                    (DIVIDENDS_TABLE, DIVIDEND_COLUMNS, pending.dividends)):
            cur.execute(
                sql.SQL("DELETE FROM {} WHERE source = %s AND date = %s AND ticker = ANY(%s)").format(
                    self._qualified(name)),
                (source, pending.day, tickers),
            )
            self._copy(cur, name, columns, rows.assign(source=source))

    def _copy(self, cur: psycopg.Cursor, name: str, columns, frame: pd.DataFrame) -> None:
        if frame.empty:
            return
        names = [c.name for c in columns]
        rows = frame[names].astype(object).where(frame[names].notna(), None)
        with cur.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(
                self._qualified(name), sql.SQL(", ").join(sql.Identifier(n) for n in names))) as copy:
            for row in rows.itertuples(index=False, name=None):
                copy.write_row(row)

    def _record_loads(self, cur: psycopg.Cursor, source: str, pending: iv._Day, inputs_loaded,
                      curve_input: Optional[str], rows: Optional[Dict[str, pa.Table]] = None) -> List[tuple]:
        """Registers each ticker with the count and the checksum of its rows in
        the table, or of `rows` when they go to the files alone. Returns
        (ticker, row_count, loaded_at in microseconds) of each."""
        recorded = []
        cur.execute("SET LOCAL extra_float_digits = 1")
        cur.execute("SET LOCAL DateStyle = 'ISO, MDY'")
        cur.execute("SET LOCAL TimeZone = 'UTC'")
        row = sql.SQL("ROW({})::text").format(
            sql.SQL(", ").join(sql.SQL("c.{}").format(sql.Identifier(n)) for n in iv._CHECKSUM_COLUMNS)
        )
        if rows is None:
            counted = sql.SQL(
                "count(c.*), md5(string_agg({row}, '|' ORDER BY c.expiry, c.root COLLATE \"C\", "
                "c.option_type COLLATE \"C\", c.strike))").format(row=row)
            stored = sql.SQL(
                "FROM {} c WHERE c.source = %(source)s AND c.ticker = %(ticker)s AND c.date = %(date)s").format(
                self._qualified(self.table.name))
        else:
            counted, stored = sql.SQL("%(rows)s::bigint, %(checksum)s::text"), sql.SQL("")
        for load in pending.loads:
            values = {}
            if rows is not None:
                held = rows.get(load["ticker"])
                values = {"rows": 0 if held is None else held.num_rows,
                          "checksum": None if held is None else option_store.checksum(held, iv._CHECKSUM_COLUMNS)}
            cur.execute(
                sql.SQL(
                    "INSERT INTO {loads} (source, ticker, date, loaded_at, input_loaded_at, row_count, checksum, "
                    "method_version, valuation_time, curve_source, curve_date, spot_date, spot_gap_bp, curve_input_source, "
                    "dividend_date, dividend_source, dividend_count) "
                    "SELECT %(source)s, %(ticker)s, %(date)s, now(), %(input_loaded_at)s, {counted}, "
                    "%(method_version)s, %(valuation_time)s, %(curve_source)s, %(curve_date)s, %(spot_date)s, "
                    "%(spot_gap_bp)s, "
                    "%(curve_input_source)s, %(dividend_date)s, %(dividend_source)s, %(dividend_count)s "
                    "{stored} "
                    "ON CONFLICT (source, ticker, date) DO UPDATE SET loaded_at = EXCLUDED.loaded_at, "
                    "input_loaded_at = EXCLUDED.input_loaded_at, row_count = EXCLUDED.row_count, "
                    "checksum = EXCLUDED.checksum, method_version = EXCLUDED.method_version, "
                    "valuation_time = EXCLUDED.valuation_time, curve_source = EXCLUDED.curve_source, "
                    "curve_date = EXCLUDED.curve_date, spot_date = EXCLUDED.spot_date, "
                    "spot_gap_bp = EXCLUDED.spot_gap_bp, "
                    "curve_input_source = EXCLUDED.curve_input_source, dividend_date = EXCLUDED.dividend_date, "
                    "dividend_source = EXCLUDED.dividend_source, dividend_count = EXCLUDED.dividend_count "
                    "RETURNING ticker, row_count, (extract(epoch FROM loaded_at) * 1000000)::bigint"
                ).format(loads=self._qualified(LOADS_TABLE), counted=counted, stored=stored),
                dict(load, **values, source=source, input_loaded_at=inputs_loaded[load["ticker"]],
                     curve_input_source=curve_input if load["curve_source"] != "fred" else None),
            )
            recorded += cur.fetchall()
        return recorded

    # -------------------------------------------------------------- days

    def days_to_compute(self, conn: psycopg.Connection, window: Window) -> List[Tuple[str, date, Tuple[str, ...]]]:
        """The (source, date, tickers) of the scope's stored chains to
        (re)compute: all of them with `window.full`, otherwise those of
        [start, end] with a ticker not yet computed, reloaded since, or
        computed by another method version.

        The tickers are the source's whole scope, whose ETFs and stocks take
        their curve from the day's ^SPX chain, with two exceptions. When only
        the method of the European chains changed, the chains, so the curve,
        are the same and ^SPX alone is recomputed. When American tickers alone are
        new (one added to the scope, or reloaded), they alone are computed:
        ^SPX's chain is read for its curve (`load_inputs`) and its rows are
        left as they are."""
        if not iv._table_exists(conn, f"{self.table.schema}.{INPUT_LOADS_TABLE}"):
            return []
        in_scope = " OR ".join("(h.source = %s AND h.ticker = ANY(%s))" for _ in SCOPE)
        scope_params: list = [x for source, tickers in SCOPE.items() for x in (source, list(tickers))]
        inputs = self._qualified(INPUT_LOADS_TABLE)
        if window.full or not iv._table_exists(conn, f"{self.table.schema}.{LOADS_TABLE}"):
            rows = conn.execute(
                sql.SQL("SELECT h.source, h.date, FALSE, NULL::text[] FROM {} h WHERE (" + in_scope + ") "
                        "AND (%s OR h.date BETWEEN %s AND %s) GROUP BY 1, 2 ORDER BY 2, 1").format(inputs),
                [*scope_params, window.full, window.start or date.min, window.end or date.max],
            ).fetchall()
        else:
            rows = conn.execute(
                sql.SQL(
                    "SELECT source, date, bool_and(european AND NOT new), "
                    "CASE WHEN bool_and(new AND NOT european) THEN array_agg(ticker) END FROM ("
                    "SELECT h.source, h.date, h.ticker, h.ticker = ANY(%s) AS european, "
                    "i.ticker IS NULL OR i.input_loaded_at < h.loaded_at AS new, i.method_version "
                    "FROM {} h LEFT JOIN {} i ON i.source = h.source AND i.ticker = h.ticker AND i.date = h.date "
                    "WHERE (" + in_scope + ") AND h.date BETWEEN %s AND %s) t "
                    "WHERE new OR method_version <> CASE WHEN european THEN %s ELSE %s END "
                    "GROUP BY 1, 2 ORDER BY 2, 1").format(inputs, self._qualified(LOADS_TABLE)),
                [list(iv.EUROPEAN_UNDERLYING), *scope_params, window.start or date.min, window.end or date.max,
                 iv.METHOD_VERSION, iv.AMERICAN_METHOD_VERSION],
            ).fetchall()
        due = {(source, day): _european(source) if european_only
               else tuple(t for t in SCOPE[source] if american is None or t in american)
               for source, day, european_only, american in rows}
        if option_store.store() is option_store.Store.FILES and iv._table_exists(conn, f"{self.table.schema}.{LOADS_TABLE}"):
            # Elsewhere `parquet-copy copy` repairs them from the table.
            for source, ticker, day in option_store.ahead(conn, self.table.name, SCOPE, window.start or date.min,
                                                          window.end or date.max, self.table.schema):
                held = due.get((source, day))
                if held is not None and ticker in held:
                    continue
                european_only = ticker in iv.EUROPEAN_UNDERLYING and held is None
                due[source, day] = _european(source) if european_only else SCOPE[source]
        return [(source, day, tickers) for (source, day), tickers in sorted(due.items(), key=lambda d: d[0][::-1])]

    def compute_and_write(self, conn: psycopg.Connection, item: _Item) -> int:
        """One (source, day), from its stored chain to its stored rows, written
        in one transaction. The tables are known to exist: adding a column
        locks a whole table, even when it is there already, and two workers
        would block each other. Returns the quotes written."""
        written = self._compute_day(conn, item, None)
        conn.commit()
        return written

    def compute_and_write_month(self, conn: psycopg.Connection, items: Sequence[_Item]) -> int:
        """The days of one source and month, in one transaction, and their files
        written once each (a file is a month): a stopped run computes again at
        most the months in hand."""
        name, source = self.table.name, items[0][0]
        sessions = [(ticker, day) for _, day, tickers in items for ticker in tickers]
        changes: Dict[Tuple[str, date], option_store.Change] = {}
        with option_store.locked(option_store.root(), option_store.parts_of(name, source, sessions)):
            written = sum(self._compute_day(conn, item, changes) for item in items)
            option_store.replace_sessions(name, source, changes)
            conn.commit()
        return written

    def _compute_day(self, conn: psycopg.Connection, item: _Item,
                     changes: Optional[Dict[Tuple[str, date], option_store.Change]]) -> int:
        source, day, tickers = item
        inputs, loaded, curve_input = load_inputs(conn, source, day, self.table.schema, tickers)
        if changes is None:
            conn.commit()  # no transaction is held open over the computation
        quotes, pending = iv.compute(inputs)
        accepted = int((pending.expiries["status"] == "accepted").sum()) if not pending.expiries.empty else 0
        logger.info(
            "%s %s %s: %d quotes, %d expiries (%d accepted), curve %s from %s", self.name, source, day,
            len(quotes), len(pending.expiries), accepted,
            pending.loads[0]["curve_source"] if pending.loads else None, curve_input,
        )
        return self.write_day(conn, source, quotes, pending, loaded, curve_input, changes)

    def run(self, db, window: Window) -> Optional[int]:
        """The days are computed and written by `CHAIN_HISTORY_IV_WORKERS`
        processes, a day by one of them and in one transaction, or a month of a
        source when files are written (`compute_and_write_month`). They finish in
        any order: a stopped run resumes from the load registry, not from a
        date."""
        workers = workers_from_environment()
        with db.connect() as conn:
            for table, loads in ((INPUT_TABLE, INPUT_LOADS_TABLE), (self.table.name, LOADS_TABLE)):
                option_store.require_tables(conn, table, loads, self.table.schema)
            days = self.days_to_compute(conn, window)
        logger.info("%s: %d (source, day) to compute, %d processes", self.name, len(days), workers)
        if not days:
            return 0
        # Before the workers, which would all create the tables at once.
        store = option_store.store()
        if store.writes_tables:
            db.ensure_table(self.table, self.write_mode, companions=self.ensure_companions)
        else:
            with db.connect() as conn:
                self.ensure_companions(conn)
        units: List[Tuple[_Item, ...]] = [(item,) for item in days]
        if store.writes_files:
            months: Dict[Tuple[str, str], List[_Item]] = {}
            for item in days:
                months.setdefault((f"{item[1]:%Y-%m}", item[0]), []).append(item)
            units = [tuple(items) for items in months.values()]
        written = 0
        if workers == 1:
            for unit in units:
                written += _write_unit(self, db, unit)
            return written
        with ProcessPoolExecutor(workers, multiprocessing.get_context("spawn"), _start_worker, (logger.getEffectiveLevel(),)) as pool:
            try:
                futures = {pool.submit(_compute_and_write, db.dsn, self.table, unit): len(unit) for unit in units}
                done = 0
                for future in as_completed(futures):
                    written += future.result()
                    before, done = done, done + futures[future]
                    if done // 100 > before // 100 or done == len(days):
                        logger.info("%s: %d of %d done, %d rows", self.name, done, len(days), written)
            except BaseException:
                # The days in hand end before the caller goes on; the others do not start.
                pool.shutdown(wait=True, cancel_futures=True)
                raise
        return written


def _start_worker(level: int) -> None:
    """A spawned process starts with no logging set up, and outlives a parent
    that is killed: it would go on writing days beside the run that resumes."""
    logging.basicConfig(level=level, format=LOG_FORMAT)
    logging.getLogger("numba").setLevel(logging.WARNING)
    parent = multiprocessing.parent_process()

    def end_with_the_parent() -> None:
        parent.join()
        os._exit(1)

    threading.Thread(target=end_with_the_parent, daemon=True).start()


def _write_unit(source: "OptionsChainHistoryIV", db, unit: Sequence[_Item]) -> int:
    with db.connect() as conn:
        if option_store.store().writes_files:
            return source.compute_and_write_month(conn, unit)
        return sum(source.compute_and_write(conn, item) for item in unit)


def _compute_and_write(dsn: str, table: TableSpec, unit: Sequence[_Item]) -> int:
    """What a worker runs."""
    source = OptionsChainHistoryIV()
    source.table = table
    return _write_unit(source, Database(dsn), unit)


#: Environment variable: how many processes compute and write days at once.
#: One by default; a backfill sets more.
WORKERS_VARIABLE = "CHAIN_HISTORY_IV_WORKERS"


def workers_from_environment() -> int:
    value = os.getenv(WORKERS_VARIABLE, "1")
    try:
        workers = int(value)
    except ValueError:
        raise ValueError(f"{WORKERS_VARIABLE}={value!r} is not a number of processes") from None
    if workers < 1:
        raise ValueError(f"{WORKERS_VARIABLE} must be at least 1, not {workers}")
    return workers


def _european(source: str) -> Tuple[str, ...]:
    return tuple(t for t in SCOPE[source] if t in iv.EUROPEAN_UNDERLYING)


def load_inputs(conn: psycopg.Connection, source: str, day: date,
                schema: str = "options", tickers: Optional[Sequence[str]] = None,
                ) -> Tuple[iv.DayInputs, Dict[str, object], Optional[str]]:
    """One source's chains of one session (its `tickers`, all by default) in the shape `options_chain_iv.compute`
    takes, the `loaded_at` of each ticker's chain_history load, and the source
    whose ^SPX chain the curve is to come from."""
    tickers = list(SCOPE[source] if tickers is None else tickers)
    chain = _history_chain(conn, schema, source, tickers, day)
    loaded = dict(conn.execute(
        sql.SQL("SELECT ticker, loaded_at FROM {}.{} WHERE source = %s AND ticker = ANY(%s) AND date = %s").format(
            sql.Identifier(schema), sql.Identifier(INPUT_LOADS_TABLE)),
        (source, tickers, day),
    ).fetchall())
    valuation = iv.valuation_time(day)
    inputs = iv.DayInputs(day=day, chain=chain, stale=np.zeros(len(chain), dtype=bool), valuation=valuation,
                          keep_spot_mismatch=True)
    curve_input: Optional[str] = source
    if chain.empty:
        return inputs, loaded, curve_input
    present = set(chain["ticker"].unique())
    american_tickers = sorted(t for t in present if t not in iv.EUROPEAN_UNDERLYING)
    underlyings = sorted({iv.EUROPEAN_UNDERLYING[t][0] for t in present if t in iv.EUROPEAN_UNDERLYING})
    session = inputs.session
    inputs.closes = {**iv._closes(conn, underlyings, session), **raw_closes(conn, american_tickers, session)}
    inputs.dividends = iv._dividend_history(conn, american_tickers, session)
    inputs.yields = iv._yields(conn, american_tickers, day)
    inputs.fred = iv._fred(conn, session)
    if not present & set(iv.EUROPEAN_UNDERLYING):
        curve_input = None
        own = (source,) if "^SPX" in SCOPE[source] else ()
        for other in dict.fromkeys((*own, *CURVE_SOURCES)):
            index = _history_chain(conn, schema, other, ["^SPX"], session)
            if not index.empty:
                inputs.index_history, curve_input = index, other
                break
    return inputs, loaded, curve_input


def _history_chain(conn: psycopg.Connection, schema: str, source: str, tickers: List[str], day: date) -> pd.DataFrame:
    """The quotes of one (source, day), a missing bid or ask as NaN. Postgres
    sends each (ticker, expiry, root, side) as one row whose strikes, bids and
    asks are strings of big-endian doubles: some three hundred rows to convert
    instead of sixty thousand."""
    if option_store.store().reads_files:
        return iv.history_files(conn, schema, source, tickers, day)
    keys = ["ticker", "expiry", "root", "option_type"]
    with conn.cursor(binary=True) as cur:
        rows = cur.execute(
            sql.SQL("SELECT ticker, expiry, root, option_type, string_agg(float8send(strike), ''), "
                    "string_agg(float8send(coalesce(bid, 'NaN')), ''), string_agg(float8send(coalesce(ask, 'NaN')), '') "
                    "FROM {}.{} WHERE source = %s AND ticker = ANY(%s) AND date = %s GROUP BY 1, 2, 3, 4").format(
                sql.Identifier(schema), sql.Identifier(INPUT_TABLE)),
            (source, tickers, day),
        ).fetchall()
    if not rows:
        iv.refuse_a_hole(conn, schema, source, tickers, day)
    columns = {name: np.frombuffer(b"".join(row[at] for row in rows), dtype=">f8").astype(float)
               for at, name in enumerate(("strike", "bid", "ask"), start=len(keys))}
    sizes = [len(row[len(keys)]) // 8 for row in rows]
    names = {name: pd.Series(np.repeat(np.array([row[at] for row in rows], dtype=object), sizes), dtype=object)
             for at, name in enumerate(keys)}
    return pd.DataFrame({**names, **columns})


def raw_closes(conn: psycopg.Connection, tickers: List[str], session: date) -> Dict[str, float]:
    """The closes as quoted that session, from `prices.raw_daily`.
    `prices.sp500_daily`, which the snapshot reads for the day it was
    written, is adjusted for the dividends paid since: SPY's 2010-03-10 close
    is 114.97 as quoted and 85.59 there."""
    if not tickers or not iv._table_exists(conn, "prices.raw_daily"):
        return {}
    rows = iv._read(conn, "SELECT ticker, close FROM prices.raw_daily WHERE ticker = ANY(%s) AND date = %s",
                    (tickers, session))
    return {r.ticker: float(r.close) for r in rows.itertuples() if r.close is not None}
