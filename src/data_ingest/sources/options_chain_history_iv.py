"""Implied vols, forwards and discounts of the option chain history (#51, part 2).

`options-chain-iv` computes the snapshot's chains; this source computes the
same quantities, by the same function (`options_chain_iv.compute`, the same
`METHOD_VERSION`), on the end-of-day chains of `options.chain_history`, for
the option-strategy backtests (quant-backtest B18, lots 3 and 4). One method
across sources: a vendor's own implied vols are not stored (docs/sources.md,
"The option chain history").

Scope of the first run (maintainer, 2026-12-21, #51): **^SPX** (roots SPX and
SPXW) of **OptionsDX** (2010-2023, 16:00 New York) and **ThetaData** (from
2023-06, the 17:15 report). The ETFs, American, come in a second run; the
GitHub mirror, which has no SPX, will take the same-day SPX curve of another
source.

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
  `prices.sp500_daily`, as for the snapshot.

Tables, in `options`: `chain_history_iv` (the columns of `chain_iv` plus
`source`), `chain_history_iv_expiries` and `chain_history_iv_loads`, every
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

#: The sources of `options.chain_history` computed, and their tickers: the
#: first run's scope (#51).
SCOPE: Dict[str, Tuple[str, ...]] = {"optionsdx": ("^SPX",), "thetadata": ("^SPX",)}

INPUT_TABLE, INPUT_LOADS_TABLE = iv.HISTORY_TABLE, iv.HISTORY_LOADS_TABLE
EXPIRIES_TABLE = "chain_history_iv_expiries"
LOADS_TABLE = "chain_history_iv_loads"

SOURCE_COLUMN = Column("source", "TEXT", nullable=False)
EXPIRY_COLUMNS = (SOURCE_COLUMN, *iv.EXPIRY_COLUMNS)
EXPIRY_KEY = ("source", *iv.EXPIRY_KEY)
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
        self._pending: Optional[Tuple[str, iv._Day, Dict[str, object]]] = None

    def fetch(self, window: Window) -> pd.DataFrame:
        raise TypeError(f"{self.name} is computed from stored tables: run it through frames(db, window)")

    # ------------------------------------------------------------ tables

    def _qualified(self, name: str) -> sql.Composed:
        return sql.SQL("{}.{}").format(sql.Identifier(self.table.schema), sql.Identifier(name))

    def ensure_companions(self, conn: psycopg.Connection) -> None:
        for name, columns, key in ((EXPIRIES_TABLE, EXPIRY_COLUMNS, EXPIRY_KEY), (LOADS_TABLE, LOAD_COLUMNS, LOAD_KEY)):
            body = ",\n    ".join([c.ddl() for c in columns] + [f"PRIMARY KEY ({', '.join(key)})"])
            conn.execute(sql.SQL("CREATE TABLE IF NOT EXISTS {} (\n    " + body + "\n)").format(self._qualified(name)))

    def after_write(self, cur: psycopg.Cursor, frame: pd.DataFrame) -> None:
        """Writes the day's expiries and registry rows with its quotes, for
        one source. A ticker that kept no quote loses the rows and registry
        row an earlier run stored for it."""
        if self._pending is None:
            return
        source, pending, inputs_loaded = self._pending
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
        cur.execute(
            sql.SQL("DELETE FROM {} WHERE source = %s AND date = %s AND ticker = ANY(%s)").format(
                self._qualified(EXPIRIES_TABLE)),
            (source, pending.day, tickers),
        )
        expiries = pending.expiries.assign(source=source)
        if not expiries.empty:
            names = [c.name for c in EXPIRY_COLUMNS]
            rows = expiries[names].astype(object).where(expiries[names].notna(), None)
            with cur.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(
                    self._qualified(EXPIRIES_TABLE), sql.SQL(", ").join(sql.Identifier(n) for n in names))) as copy:
                for row in rows.itertuples(index=False, name=None):
                    copy.write_row(row)
        self._record_loads(cur, source, pending, inputs_loaded)

    def _record_loads(self, cur: psycopg.Cursor, source: str, pending: iv._Day, inputs_loaded) -> None:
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
                    "method_version, valuation_time, curve_source, curve_date, spot_date) "
                    "SELECT %(source)s, %(ticker)s, %(date)s, now(), %(input_loaded_at)s, count(c.*), "
                    "md5(string_agg({row}, '|' ORDER BY c.expiry, c.root COLLATE \"C\", "
                    "c.option_type COLLATE \"C\", c.strike)), "
                    "%(method_version)s, %(valuation_time)s, %(curve_source)s, %(curve_date)s, %(spot_date)s "
                    "FROM {chain} c WHERE c.source = %(source)s AND c.ticker = %(ticker)s AND c.date = %(date)s "
                    "ON CONFLICT (source, ticker, date) DO UPDATE SET loaded_at = EXCLUDED.loaded_at, "
                    "input_loaded_at = EXCLUDED.input_loaded_at, row_count = EXCLUDED.row_count, "
                    "checksum = EXCLUDED.checksum, method_version = EXCLUDED.method_version, "
                    "valuation_time = EXCLUDED.valuation_time, curve_source = EXCLUDED.curve_source, "
                    "curve_date = EXCLUDED.curve_date, spot_date = EXCLUDED.spot_date"
                ).format(loads=self._qualified(LOADS_TABLE), row=row, chain=self._qualified(self.table.name)),
                dict(load, source=source, input_loaded_at=inputs_loaded[load["ticker"]]),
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
        logger.info("%s: %d (source, day) to compute", self.name, len(days))
        for source, day in days:
            with db.connect() as conn:
                inputs, loaded = load_inputs(conn, source, day, self.table.schema)
            quotes, pending = iv.compute(inputs)
            self._pending = (source, pending, loaded)
            accepted = int((pending.expiries["status"] == "accepted").sum()) if not pending.expiries.empty else 0
            logger.info(
                "%s %s %s: %d quotes, %d expiries (%d accepted), curve %s", self.name, source, day, len(quotes),
                len(pending.expiries), accepted, pending.loads[0]["curve_source"] if pending.loads else None,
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


def load_inputs(conn: psycopg.Connection, source: str, day: date,
                schema: str = "options") -> Tuple[iv.DayInputs, Dict[str, object]]:
    """One source's chains of one session in the shape `options_chain_iv.compute`
    takes, and the `loaded_at` of each ticker's chain_history load."""
    tickers = list(SCOPE[source])
    chain = iv._read(
        conn,
        sql.SQL("SELECT date, ticker, expiry, root, option_type, strike, bid, ask, last_trade_date "
                "FROM {}.{} WHERE source = %s AND ticker = ANY(%s) AND date = %s").format(
            sql.Identifier(schema), sql.Identifier(INPUT_TABLE)),
        (source, tickers, day),
    )
    loaded = dict(conn.execute(
        sql.SQL("SELECT ticker, loaded_at FROM {}.{} WHERE source = %s AND ticker = ANY(%s) AND date = %s").format(
            sql.Identifier(schema), sql.Identifier(INPUT_LOADS_TABLE)),
        (source, tickers, day),
    ).fetchall())
    valuation = iv.valuation_time(day)
    inputs = iv.DayInputs(day=day, chain=chain, stale=np.zeros(len(chain), dtype=bool), valuation=valuation)
    if not chain.empty:
        underlyings = sorted({iv.EUROPEAN_UNDERLYING[t][0] for t in tickers if t in iv.EUROPEAN_UNDERLYING})
        inputs.closes = iv._closes(conn, underlyings, inputs.session)
        inputs.fred = iv._fred(conn, day)
    return inputs, loaded
