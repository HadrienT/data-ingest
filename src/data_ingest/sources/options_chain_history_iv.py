"""Implied vols, forwards and discounts of the option chain history (#51, part 2).

`options-chain-iv` computes the snapshot's chains; this source computes the
same quantities, by the same function (`options_chain_iv.compute`, the same
`METHOD_VERSION`), on the end-of-day chains of `options.chain_history`, for
the option-strategy backtests (quant-backtest B18, lots 3 and 4). One method
across sources: a vendor's own implied vols are not stored (docs/sources.md,
"The option chain history").

Scope (`SCOPE`, #51): ^SPX (roots SPX and SPXW), SPY, QQQ and IWM, wherever a
source has them: **OptionsDX** (2010-2023, 16:00 New York), **ThetaData**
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
  adjusted). An ETF's spot is its close as quoted, from `prices.raw_daily`:
  `prices.sp500_daily` is adjusted for the dividends paid since it was read.
- **Dividends.** The American forwards carry the cash dividends known at the
  session (`_dividend_history` reads no later ex-date, #87), projected as for
  the snapshot; their schedule is in `chain_history_iv_dividends`.

Tables, in `options`: `chain_history_iv` (the columns of `chain_iv` plus
`source`), `chain_history_iv_expiries`, `chain_history_iv_dividends` and
`chain_history_iv_loads`, every
key led by `source`. A load row says which `chain_history_loads` load it was
computed from (`input_loaded_at`), so a reloaded chain is recomputed.

Runs: manual (`schedule = None`). `ingest run options-chain-history-iv
--start A --end B` computes the days of [A, B] not yet computed, computed by
another `METHOD_VERSION`, or whose chain was reloaded since; `--full`
recomputes every day of the history. A stopped backfill resumes where it
stopped.
"""

from __future__ import annotations

import logging
import multiprocessing
import os
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from typing import Dict, Iterator, List, Optional, Tuple

import numpy as np
import pandas as pd
import psycopg
from psycopg import sql

from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode
from . import options_chain_iv as iv

logger = logging.getLogger("data_ingest.options_chain_history_iv")

#: The sources of `options.chain_history` computed, and their tickers (#51):
#: every ticker each source has but ^XSP.
SCOPE: Dict[str, Tuple[str, ...]] = {
    "optionsdx": ("^SPX", "SPY", "QQQ"),
    "thetadata": ("^SPX", "SPY", "QQQ", "IWM"),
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
    #: The source whose ^SPX chain gave the curve: this one, another (the
    #: mirror's), or NULL on FRED's.
    Column("curve_input_source", "TEXT"),
    Column("dividend_date", "DATE"),
    Column("dividend_source", "TEXT"),
    Column("dividend_count", "INTEGER"),
)
LOAD_KEY = ("source", "ticker", "date")


class OptionsChainHistoryIV(Source):
    name = "options-chain-history-iv"
    description = "Implied vols, forwards and discounts of the option chain history, SPX first (manual, computed)"
    write_mode = WriteMode.SNAPSHOT
    schedule = None
    lookback_days = 0

    table = TableSpec(
        schema="options",
        name="chain_history_iv",
        columns=(SOURCE_COLUMN, *iv.OptionsChainIV.table.columns),
        primary_key=("source", *iv.OptionsChainIV.table.primary_key),
        indexes=(("source", "ticker", "date"),),
        snapshot_key=("source", "ticker", "date"),
    )

    def __init__(self) -> None:
        self._pending: Optional[Tuple[str, iv._Day, Dict[str, object], Optional[str]]] = None

    def fetch(self, window: Window) -> pd.DataFrame:
        raise TypeError(f"{self.name} is computed from stored tables: run it through frames(db, window)")

    # ------------------------------------------------------------ tables

    def _qualified(self, name: str) -> sql.Composed:
        return sql.SQL("{}.{}").format(sql.Identifier(self.table.schema), sql.Identifier(name))

    def ensure_companions(self, conn: psycopg.Connection) -> None:
        for name, columns, key in ((EXPIRIES_TABLE, EXPIRY_COLUMNS, EXPIRY_KEY), (LOADS_TABLE, LOAD_COLUMNS, LOAD_KEY),
                                   (DIVIDENDS_TABLE, DIVIDEND_COLUMNS, DIVIDEND_KEY)):
            body = ",\n    ".join([c.ddl() for c in columns] + [f"PRIMARY KEY ({', '.join(key)})"])
            conn.execute(sql.SQL("CREATE TABLE IF NOT EXISTS {} (\n    " + body + "\n)").format(self._qualified(name)))

    def after_write(self, cur: psycopg.Cursor, frame: pd.DataFrame) -> None:
        """Writes the day's expiries and registry rows with its quotes, for
        one source. A ticker that kept no quote loses the rows and registry
        row an earlier run stored for it."""
        if self._pending is None:
            return
        source, pending, inputs_loaded, curve_input = self._pending
        tickers = [load["ticker"] for load in pending.loads] + list(pending.unusable) + list(pending.withheld)
        written = set(frame["ticker"].unique()) if "ticker" in frame else set()
        empty = [t for t in tickers if t not in written]
        if empty:
            for name in (self.table.name, LOADS_TABLE):
                cur.execute(
                    sql.SQL("DELETE FROM {} WHERE source = %s AND date = %s AND ticker = ANY(%s)").format(
                        self._qualified(name)),
                    (source, pending.day, empty),
                )
        for name, columns, rows in ((EXPIRIES_TABLE, EXPIRY_COLUMNS, pending.expiries),
                                    (DIVIDENDS_TABLE, DIVIDEND_COLUMNS, pending.dividends)):
            cur.execute(
                sql.SQL("DELETE FROM {} WHERE source = %s AND date = %s AND ticker = ANY(%s)").format(
                    self._qualified(name)),
                (source, pending.day, tickers),
            )
            self._copy(cur, name, columns, rows.assign(source=source))
        self._record_loads(cur, source, pending, inputs_loaded, curve_input)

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
                      curve_input: Optional[str]) -> None:
        cur.execute("SET LOCAL extra_float_digits = 1")
        cur.execute("SET LOCAL DateStyle = 'ISO, MDY'")
        cur.execute("SET LOCAL TimeZone = 'UTC'")
        row = sql.SQL("ROW({})::text").format(
            sql.SQL(", ").join(sql.SQL("c.{}").format(sql.Identifier(n)) for n in iv._CHECKSUM_COLUMNS)
        )
        for load in pending.loads:
            cur.execute(
                sql.SQL(
                    "INSERT INTO {loads} (source, ticker, date, loaded_at, input_loaded_at, row_count, checksum, "
                    "method_version, valuation_time, curve_source, curve_date, spot_date, curve_input_source, "
                    "dividend_date, dividend_source, dividend_count) "
                    "SELECT %(source)s, %(ticker)s, %(date)s, now(), %(input_loaded_at)s, count(c.*), "
                    "md5(string_agg({row}, '|' ORDER BY c.expiry, c.root COLLATE \"C\", "
                    "c.option_type COLLATE \"C\", c.strike)), "
                    "%(method_version)s, %(valuation_time)s, %(curve_source)s, %(curve_date)s, %(spot_date)s, "
                    "%(curve_input_source)s, %(dividend_date)s, %(dividend_source)s, %(dividend_count)s "
                    "FROM {chain} c WHERE c.source = %(source)s AND c.ticker = %(ticker)s AND c.date = %(date)s "
                    "ON CONFLICT (source, ticker, date) DO UPDATE SET loaded_at = EXCLUDED.loaded_at, "
                    "input_loaded_at = EXCLUDED.input_loaded_at, row_count = EXCLUDED.row_count, "
                    "checksum = EXCLUDED.checksum, method_version = EXCLUDED.method_version, "
                    "valuation_time = EXCLUDED.valuation_time, curve_source = EXCLUDED.curve_source, "
                    "curve_date = EXCLUDED.curve_date, spot_date = EXCLUDED.spot_date, "
                    "curve_input_source = EXCLUDED.curve_input_source, dividend_date = EXCLUDED.dividend_date, "
                    "dividend_source = EXCLUDED.dividend_source, dividend_count = EXCLUDED.dividend_count"
                ).format(loads=self._qualified(LOADS_TABLE), row=row, chain=self._qualified(self.table.name)),
                dict(load, source=source, input_loaded_at=inputs_loaded[load["ticker"]],
                     curve_input_source=curve_input if load["curve_source"] != "fred" else None),
            )

    # -------------------------------------------------------------- days

    def days_to_compute(self, conn: psycopg.Connection, window: Window) -> List[Tuple[str, date]]:
        """The (source, date) of the scope's stored chains to (re)compute: all
        of them with `window.full`, otherwise those of [start, end] not yet
        computed, computed by another METHOD_VERSION, or reloaded since."""
        if not iv._table_exists(conn, f"{self.table.schema}.{INPUT_LOADS_TABLE}"):
            return []
        conditions = [sql.SQL("(" + " OR ".join(
            "(h.source = %s AND h.ticker = ANY(%s))" for _ in SCOPE) + ")")]
        params: list = [x for source, tickers in SCOPE.items() for x in (source, list(tickers))]
        if not window.full:
            conditions.append(sql.SQL("h.date BETWEEN %s AND %s"))
            params += [window.start or date.min, window.end or date.max]
        computed = iv._table_exists(conn, f"{self.table.schema}.{LOADS_TABLE}")
        join = sql.SQL("")
        if computed and not window.full:
            join = sql.SQL("LEFT JOIN {} i ON i.source = h.source AND i.ticker = h.ticker AND i.date = h.date").format(
                self._qualified(LOADS_TABLE))
            conditions.append(sql.SQL(
                "(i.ticker IS NULL OR i.input_loaded_at < h.loaded_at OR i.method_version <> %s)"))
            params.append(iv.METHOD_VERSION)
        query = sql.SQL("SELECT DISTINCT h.source, h.date FROM {} h {} WHERE {} ORDER BY 2, 1").format(
            self._qualified(INPUT_LOADS_TABLE), join, sql.SQL(" AND ").join(conditions))
        return [(s, d) for s, d in conn.execute(query, params).fetchall()]

    def frames(self, db, window: Window) -> Iterator[pd.DataFrame]:
        with db.connect() as conn:
            days = self.days_to_compute(conn, window)
        workers = workers_from_environment()
        logger.info("%s: %d (source, day) to compute, %d process(es)", self.name, len(days), workers)
        for source, day, (quotes, pending, loaded, curve_input) in computed(db.dsn, self.table.schema, days, workers):
            self._pending = (source, pending, loaded, curve_input)
            accepted = int((pending.expiries["status"] == "accepted").sum()) if not pending.expiries.empty else 0
            logger.info(
                "%s %s %s: %d quotes, %d expiries (%d accepted), curve %s from %s", self.name, source, day,
                len(quotes), len(pending.expiries), accepted,
                pending.loads[0]["curve_source"] if pending.loads else None, curve_input,
            )
            if quotes.empty:
                # The runner writes nothing for an empty frame: clear what an
                # earlier computation stored, in a transaction of its own.
                with db.connect() as conn:
                    if iv._table_exists(conn, f"{self.table.schema}.{LOADS_TABLE}"):
                        with conn.cursor() as cur:
                            self.after_write(cur, quotes)
                continue
            yield quotes.assign(source=source)
        self._pending = None


#: Environment variable: how many processes compute days at once. One by
#: default; a backfill sets more (an ETF day takes 15 to 55 s on one core,
#: most of it in the Leisen-Reimer tree). The days are written in order, one
#: at a time, by the calling process.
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


def compute_one(dsn: str, schema: str, source: str, day: date):
    """One (source, day) from the database to its rows: what a worker runs."""
    with psycopg.connect(dsn) as conn:
        inputs, loaded, curve_input = load_inputs(conn, source, day, schema)
    quotes, pending = iv.compute(inputs)
    return quotes, pending, loaded, curve_input


def computed(dsn: str, schema: str, days: List[Tuple[str, date]], workers: int):
    """(source, day, result) of each of `days`, in their order. With more than
    one worker, at most twice as many days are in flight as there are
    workers, so memory stays bounded however long the backfill."""
    if workers == 1:
        for source, day in days:
            yield source, day, compute_one(dsn, schema, source, day)
        return
    with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn")) as pool:
        pending: deque = deque()
        queue = iter(days)
        for source, day in queue:
            pending.append((source, day, pool.submit(compute_one, dsn, schema, source, day)))
            if len(pending) >= 2 * workers:
                break
        while pending:
            source, day, future = pending.popleft()
            nxt = next(queue, None)
            if nxt is not None:
                pending.append((*nxt, pool.submit(compute_one, dsn, schema, *nxt)))
            yield source, day, future.result()


def load_inputs(conn: psycopg.Connection, source: str, day: date,
                schema: str = "options") -> Tuple[iv.DayInputs, Dict[str, object], Optional[str]]:
    """One source's chains of one session in the shape `options_chain_iv.compute`
    takes, the `loaded_at` of each ticker's chain_history load, and the source
    whose ^SPX chain the curve is to come from."""
    tickers = list(SCOPE[source])
    chain = _history_chain(conn, schema, source, tickers, day)
    loaded = dict(conn.execute(
        sql.SQL("SELECT ticker, loaded_at FROM {}.{} WHERE source = %s AND ticker = ANY(%s) AND date = %s").format(
            sql.Identifier(schema), sql.Identifier(INPUT_LOADS_TABLE)),
        (source, tickers, day),
    ).fetchall())
    valuation = iv.valuation_time(day)
    inputs = iv.DayInputs(day=day, chain=chain, stale=np.zeros(len(chain), dtype=bool), valuation=valuation)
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
    inputs.fred = iv._fred(conn, day)
    if not present & set(iv.EUROPEAN_UNDERLYING):
        curve_input = None
        for other in CURVE_SOURCES:
            index = _history_chain(conn, schema, other, ["^SPX"], session)
            if not index.empty:
                inputs.index_history, curve_input = index, other
                break
    return inputs, loaded, curve_input


def _history_chain(conn: psycopg.Connection, schema: str, source: str, tickers: List[str], day: date) -> pd.DataFrame:
    return iv._read(
        conn,
        sql.SQL("SELECT date, ticker, expiry, root, option_type, strike, bid, ask, last_trade_date "
                "FROM {}.{} WHERE source = %s AND ticker = ANY(%s) AND date = %s").format(
            sql.Identifier(schema), sql.Identifier(INPUT_TABLE)),
        (source, tickers, day),
    )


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
