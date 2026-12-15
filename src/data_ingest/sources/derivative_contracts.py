"""Every listed contract quant-trading may trade or mark, dated, in
`refdata.contracts`: one row per contract and per version of its terms.

Two origins, both stated per row in `origin`:

- **Options**, from the stored chains (`options.chain_snapshot`): every
  (root, expiry, right, strike) of a known trading class (`_derivatives.py`:
  SPX, SPXW, XSP and the equity roots of options-chain-snapshot) gets a row
  the first time a snapshot shows it. `valid_from` is that snapshot's day:
  the day the contract is known to be listed, not the day it was. A strike
  listed during a session is in the table only after the evening's snapshot.
  A root that is not a known class (an adjusted root such as AAPL1, a root
  such as SPXO) is left out and counted in the log: its terms are not known.
- **Futures**, from the quarterly listing rule (`_derivatives.py`), for
  every product from its `valid_from` to a little over a year ahead.

**Terms** are the product's (multiplier, tick, exercise style, settlement
type and time, deliverable), plus what is the contract's own: the expiry, the
last trading day (the session before the expiry for the AM-settled SPX root,
whose trading stops the evening before its Special Opening Quotation; the
expiry for every other), the strike, the right and the OSI symbol. `valid_to`
is the expiry: the contract does not exist after it.

**No IBKR contract id.** The table holds no `conId`: quant-trading reads it
from IBKR's contract details, builds the contract's key from them and checks
that key against this table, a disagreement stopping its day. Storing the id
here would mean an IBKR session in data-ingest, sharing quant-trading's
gateway, for a value quant-trading already gets where it needs it.

**Adjustments.** An OCC adjustment (split, spin-off, special dividend)
changes a contract's deliverable: OCC gives it a new root (AAPL1) and the
multiplier or the deliverable changes, which changes its quant-trading key
(`x<multiplier>`). It is stored as a new version, never by editing the old
row: the old key's row gets `valid_to` the day before the adjustment takes
effect, and the new key's row starts that day, with `adjusted_from` naming
the old key. The adjusted versions are not written yet (#49): OCC's
Information Memos, which state the new deliverable, may not be read by a
program (OCC's website terms; docs/refdata.md). Until they are, an adjusted
root is skipped (above), so an adjusted contract is missing rather than
wrong, and quant-trading fails closed on it.

**Checks.** No two versions of a contract may be valid on the same day: an
exclusion constraint on (contract_key, [valid_from, valid_to]). A write that
would store a contract the constraint refuses fails the run instead of being
dropped. Each contract takes the terms of its product, whose values are
tested against the exchanges' specifications (tests/unit/test_refdata.py).

An adjusted root (a digit in the root: AAPL1, 2AAPL) seen in the chains of
the run's window must be accounted for by an OCC memo copied by hand into
`_derivatives.OCC_MEMOS`. One that is not fails the run, after the other
contracts are written: the adjustment is then seen the day it reaches the
chains, rather than when quant-trading misses a contract. What can be
wrong: the check only sees what the chains show, and Yahoo's chains may
leave an adjusted root out; an adjustment that keeps the root (a 4-for-1
split, where OCC divides the strikes and multiplies the positions) has no
digit to see: its contracts read as new strikes of the same class, and the
old strikes' rows stay valid to their expiry, contracts that no longer exist
reading as listed.

Runs after options-chain-snapshot. A routine run reads the snapshots of its
lookback; `--full` reads every stored one, which the first run should do.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from typing import Iterator, List, Optional

import pandas as pd
import psycopg
from psycopg import sql

from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode
from ._derivatives import (
    LISTED_BEFORE_EXPIRY,
    PRODUCTS,
    Product,
    contract_key,
    ensure_no_overlap,
    occ_symbol,
    quarterly_expiries,
    unexplained_adjusted_roots,
)

logger = logging.getLogger("data_ingest.derivative_contracts")

#: How far ahead futures contracts are generated.
FUTURES_AHEAD = timedelta(days=400)


@lru_cache(maxsize=1)
def _cboe_sessions() -> tuple:
    import pandas_market_calendars as mcal

    schedule = mcal.get_calendar("CBOE_Index_Options").schedule("2000-01-01", f"{date.today().year + 3}-12-31")
    return tuple(sorted(schedule.index.date))


def previous_session(day: date, sessions: Optional[tuple] = None) -> date:
    import bisect

    sessions = _cboe_sessions() if sessions is None else sessions
    i = bisect.bisect_left(sessions, day)
    if i == 0:
        raise ValueError(f"no session before {day}")
    return sessions[i - 1]


def last_trading_day(product: Product, expiry: date, sessions: Optional[tuple] = None) -> date:
    """The AM-settled index options stop trading the session before their
    expiry; futures stop on the expiry morning, other options at its close."""
    if product.sec_type == "OPT" and product.settlement_time == "am":
        return previous_session(expiry, sessions)
    return expiry


def _row(product: Product, expiry: date, valid_from: date, origin: str, right: Optional[str] = None,
         strike: Optional[Decimal] = None, sessions: Optional[tuple] = None) -> dict:
    return {
        "contract_key": contract_key(product, expiry, right, strike),
        "valid_from": valid_from,
        "valid_to": expiry,
        "sec_type": product.sec_type,
        "symbol": product.symbol,
        "trading_class": product.trading_class,
        "exchange": product.exchange,
        "currency": "USD",
        "multiplier": product.multiplier,
        "tick_size": product.tick_size,
        "expiry": expiry,
        "last_trading_day": last_trading_day(product, expiry, sessions),
        "timezone": product.timezone,
        "option_right": right,
        "strike": strike,
        "exercise_style": product.exercise_style,
        "settlement_type": product.settlement_type,
        "settlement_time": product.settlement_time,
        "deliverable": product.deliverable,
        "occ_symbol": occ_symbol(product.trading_class, expiry, right, strike) if right else None,
        "adjusted_from": None,
        "origin": origin,
    }


def futures_rows(first: date, last: date, nyse: Optional[frozenset] = None) -> List[dict]:
    """The quarterly contracts of every futures product expiring in
    [first, last], from its product's `valid_from`."""
    rows = []
    for product in PRODUCTS.values():
        if product.sec_type != "FUT":
            continue
        for expiry in quarterly_expiries(max(first, product.valid_from), last, nyse):
            valid_from = max(product.valid_from, expiry - LISTED_BEFORE_EXPIRY)
            rows.append(_row(product, expiry, valid_from, "listing-rule"))
    return rows


def option_rows(seen: pd.DataFrame, sessions: Optional[tuple] = None) -> tuple[List[dict], int]:
    """Rows for the chain's (root, expiry, option_type, strike, first_seen),
    and how many were left out for an unknown root."""
    rows, unknown = [], 0
    for r in seen.itertuples(index=False):
        product = PRODUCTS.get(r.root)
        if product is None or product.sec_type != "OPT" or r.expiry < product.valid_from:
            unknown += 1
            continue
        strike = Decimal(str(round(float(r.strike), 3)))
        right = "C" if r.option_type == "call" else "P"
        rows.append(_row(product, r.expiry, max(r.first_seen, product.valid_from), "chain", right, strike, sessions))
    return rows, unknown


def check_adjusted_roots(seen: pd.DataFrame, name: str = "derivative-contracts") -> None:
    """Fails when the chain's (root, ..., first_seen) rows hold an adjusted
    root no OCC memo accounts for. Run after the frame is written, so the
    other contracts are stored all the same."""
    if seen.empty:
        return
    first_seen = seen.groupby("root")["first_seen"].min().to_dict()
    unexplained = unexplained_adjusted_roots(first_seen)
    if not unexplained:
        return
    for root, why in unexplained.items():
        logger.error("%s: adjusted root %s %s", name, root, why)
    raise RuntimeError(
        f"{name}: {len(unexplained)} adjusted roots without an OCC memo ({', '.join(unexplained)}): "
        "read their Information Memo on infomemo.theocc.com and add it to _derivatives.OCC_MEMOS"
    )


class DerivativeContracts(Source):
    name = "derivative-contracts"
    description = "Listed index futures, index and equity option contracts, dated (refdata)"
    write_mode = WriteMode.APPEND
    inputs = ("options-chain-snapshot",)
    lookback_days = 5
    coverage = ()  # dated by validity, not by how far the data goes
    #: The table the option contracts are read from (schema, name).
    chain = ("options", "chain_snapshot")

    table = TableSpec(
        schema="refdata",
        name="contracts",
        columns=(
            Column("contract_key", "TEXT", nullable=False),  # quant-trading's Contract.key
            Column("valid_from", "DATE", nullable=False),
            Column("valid_to", "DATE"),  # last day valid; the expiry
            Column("sec_type", "TEXT", nullable=False),  # FUT, OPT
            Column("symbol", "TEXT", nullable=False),  # the underlying
            Column("trading_class", "TEXT", nullable=False),
            Column("exchange", "TEXT", nullable=False),
            Column("currency", "TEXT", nullable=False),
            Column("multiplier", "NUMERIC", nullable=False),
            Column("tick_size", "NUMERIC", nullable=False),
            Column("expiry", "DATE", nullable=False),
            Column("last_trading_day", "DATE", nullable=False),
            Column("timezone", "TEXT", nullable=False),
            Column("option_right", "TEXT"),  # C, P
            Column("strike", "NUMERIC"),
            Column("exercise_style", "TEXT"),
            Column("settlement_type", "TEXT", nullable=False),
            Column("settlement_time", "TEXT"),  # am (SOQ), pm (close)
            Column("deliverable", "TEXT", nullable=False),
            Column("occ_symbol", "TEXT"),
            Column("adjusted_from", "TEXT"),  # the key an OCC adjustment replaced
            Column("origin", "TEXT", nullable=False),  # chain, listing-rule
        ),
        primary_key=("contract_key", "valid_from"),
        indexes=(("trading_class", "expiry"),),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        raise NotImplementedError("derivative-contracts reads the database: see frames")

    def frames(self, db, window: Window) -> Iterator[pd.DataFrame]:
        today = datetime.now(timezone.utc).date()
        start = None if window.full else (window.start or today)
        rows = futures_rows(date(2000, 1, 1), today + FUTURES_AHEAD)
        with db.connect() as conn:
            seen = self._seen_in_chains(conn, start)
            options, unknown = option_rows(seen)
            if unknown:
                logger.info("%s: %d chain contracts of an unknown root left out", self.name, unknown)
            rows += options
            stored = self._stored_keys(conn, start)
        frame = pd.DataFrame(rows, columns=self.table.column_names)
        new = frame[~frame["contract_key"].isin(stored)].reset_index(drop=True)
        logger.info("%s: %d contracts, %d new", self.name, len(frame), len(new))
        yield new
        check_adjusted_roots(seen, self.name)

    def _seen_in_chains(self, conn: psycopg.Connection, start: Optional[date]) -> pd.DataFrame:
        columns = ["root", "expiry", "option_type", "strike", "first_seen"]
        if conn.execute("SELECT to_regclass(%s)", (".".join(self.chain),)).fetchone()[0] is None:
            return pd.DataFrame(columns=columns)
        where = sql.SQL("WHERE date >= %s") if start else sql.SQL("")
        query = sql.SQL(
            "SELECT root, expiry, option_type, strike, MIN(date) FROM {}.{} {} "
            "GROUP BY root, expiry, option_type, strike"
        ).format(sql.Identifier(self.chain[0]), sql.Identifier(self.chain[1]), where)
        return pd.DataFrame(conn.execute(query, (start,) if start else ()).fetchall(), columns=columns)

    def _stored_keys(self, conn: psycopg.Connection, start: Optional[date]) -> set:
        """The keys already stored that the frame could repeat: every one on
        a full run, else those still valid at the window's start (a
        snapshot of that day or later only shows contracts expiring then or
        later)."""
        target = sql.SQL("{}.{}").format(sql.Identifier(self.table.schema), sql.Identifier(self.table.name))
        if conn.execute("SELECT to_regclass(%s)", (self.table.qualified,)).fetchone()[0] is None:
            return set()
        if start is None:
            found = conn.execute(sql.SQL("SELECT contract_key FROM {}").format(target))
        else:
            found = conn.execute(
                sql.SQL("SELECT contract_key FROM {} WHERE sec_type = 'FUT' OR valid_to >= %s").format(target), (start,)
            )
        return {r[0] for r in found}

    def ensure_companions(self, conn: psycopg.Connection) -> None:
        ensure_no_overlap(conn, self.table.schema, self.table.name, ("contract_key",))

    def after_write(self, cur: psycopg.Cursor, frame: pd.DataFrame) -> None:
        """Fails the write when a row was not stored: an append skips a row
        that conflicts, and a conflict here is a version overlapping one
        already stored, which must not pass silently."""
        cur.execute(
            sql.SQL(
                "SELECT t.k FROM unnest(%s::text[], %s::date[]) AS t(k, f) "
                "LEFT JOIN {}.{} c ON c.contract_key = t.k AND c.valid_from = t.f WHERE c.contract_key IS NULL"
            ).format(sql.Identifier(self.table.schema), sql.Identifier(self.table.name)),
            (list(frame["contract_key"]), list(frame["valid_from"])),
        )
        missing = [r[0] for r in cur.fetchall()]
        if missing:
            raise RuntimeError(f"{self.name}: {len(missing)} contracts overlap a stored version, e.g. {missing[:3]}")
