"""Every listed contract quant-trading may trade or mark, dated, in
`refdata.contracts`: one row per contract and per version of its terms.

Two origins, both stated per row in `origin`:

- **Options**, from the stored chains (`options.chain_snapshot`): every
  (root, expiry, right, strike) of a known trading class (`_derivatives.py`:
  SPX, SPXW, SPXO, XSP and the equity roots of options-chain-snapshot) gets a row
  the first time a snapshot shows it. `valid_from` is that snapshot's day:
  the day the contract is known to be listed, not the day it was. A strike
  listed during a session is in the table only after the evening's snapshot.
  A root that is not a known class (an adjusted root such as AAPL1) is left out and counted in the log: its terms are not known.
  A row whose strike no listed contract can have (`options/strikes.py`, #124) is left out and logged too.
- **Futures**, from the quarterly listing rule (`_derivatives.py`), for
  every product from its `valid_from` to a little over a year ahead.

**Terms** are the product's (multiplier, tick, exercise style, settlement
type and time, deliverable), plus what is the contract's own: the expiry, the
last trading day (the session before the expiry for the AM-settled SPX and SPXO roots,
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
leave an adjusted root out.

**Splits** (#61). A whole-number split keeps the root: OCC divides the
strikes and multiplies the positions, and nothing in the chains says so. The
splits come from `prices.splits` (`equity-splits`). On the effective date,
every contract of the class is another one: the versions open the day before
are closed on it, and the contracts the chains show from that date start new
versions. A strike can come back under the same key (400 before a 4-for-1
split is 100 after it, and there was a 100 before): that is two versions of
one key, not a contract already stored. Closing is safe if Yahoo is wrong
about the split: the contracts still listed come back from the chains.

Any other ratio (3-for-2, a reverse split, a spin-off, which Yahoo gives as
an odd split) changes the deliverable: the old contracts move to an adjusted
root. They are closed the same way, and the run fails, after the write, until
a memo in `OCC_MEMOS` with that effective date accounts for it, whether or
not the chains show the adjusted root. What can be wrong: Yahoo gives a split
on its effective date, so during that session, before this source runs in
the evening, the old strikes still read as listed.

Runs after options-chain-snapshot and equity-splits. A routine run reads the snapshots of its
lookback; `--full` reads every stored one, which the first run should do. A
class with no contract stored yet (SPXO when its terms were added, #130) is read
from its first snapshot by any run: `valid_from` is never edited, so a routine
run would otherwise date its contracts from the window's start for good.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

import pandas as pd
import psycopg
from psycopg import sql

from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode
from ..options import strikes
from ._derivatives import (
    LISTED_BEFORE_EXPIRY,
    OCC_MEMOS,
    PRODUCTS,
    OccMemo,
    Product,
    Split,
    contract_key,
    ensure_no_overlap,
    occ_symbol,
    quarterly_expiries,
    unexplained_adjusted_roots,
    unexplained_splits,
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
    and how many were left out for an unknown root. With a column `until`,
    the effective date of the root's next split, the contract is closed the
    day before it. A strike no listed contract can have (options/strikes.py,
    #124) is a corrupt row, left out and logged: a contract stored here is
    never edited."""
    rows, unknown, corrupt = [], 0, {}
    for r in seen.itertuples(index=False):
        product = PRODUCTS.get(r.root)
        if product is None or product.sec_type != "OPT" or r.expiry < product.valid_from:
            unknown += 1
            continue
        strike = Decimal(str(round(float(r.strike), 3)))
        if strikes.off_grid(r.root, float(strike)):
            corrupt[r.root] = corrupt.get(r.root, 0) + 1
            continue
        right = "C" if r.option_type == "call" else "P"
        row = _row(product, r.expiry, max(r.first_seen, product.valid_from), "chain", right, strike, sessions)
        until = getattr(r, "until", None)
        if until is not None and not pd.isna(until):
            row["valid_to"] = min(r.expiry, until - timedelta(days=1))
            if row["valid_to"] < row["valid_from"]:
                continue
        rows.append(row)
    if corrupt:
        logger.warning("derivative-contracts: chain rows with a strike off the listed grid left out: %s", corrupt)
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


def check_splits(splits: Sequence[Split], start: Optional[date], name: str = "derivative-contracts",
                 memos: Sequence[OccMemo] = OCC_MEMOS) -> None:
    """Fails on a split effective from `start` (None: any) that changes the
    contracts' deliverable and that no OCC memo accounts for. Run after the
    frame is written, as `check_adjusted_roots`."""
    unexplained = unexplained_splits([s for s in splits if start is None or s.effective >= start], memos)
    if not unexplained:
        return
    for split in unexplained:
        logger.error("%s: %s split %g for 1 on %s: OCC moves its contracts to an adjusted root, no memo names it",
                     name, split.root, split.ratio, split.effective)
    raise RuntimeError(
        f"{name}: {len(unexplained)} splits that adjust the deliverable without an OCC memo "
        f"({', '.join(f'{s.root} {s.effective}' for s in unexplained)}): read their Information Memo on "
        "infomemo.theocc.com and add it to _derivatives.OCC_MEMOS"
    )


def not_stored(rows: List[dict], stored: Dict[str, List[Tuple[date, date]]]) -> List[dict]:
    """The rows whose key has no stored version valid on one of their days."""
    return [r for r in rows if not any(first <= r["valid_to"] and r["valid_from"] <= last
                                       for first, last in stored.get(r["contract_key"], ()))]


class DerivativeContracts(Source):
    name = "derivative-contracts"
    description = "Listed index futures, index and equity option contracts, dated (refdata)"
    write_mode = WriteMode.APPEND
    inputs = ("options-chain-snapshot", "equity-splits")
    lookback_days = 5
    coverage = ()  # dated by validity, not by how far the data goes
    #: The table the option contracts are read from (schema, name).
    chain = ("options", "chain_snapshot")
    #: The table the splits are read from.
    splits = ("prices", "splits")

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
            splits = self._splits(conn, today)
            closed_from = self._close_at_splits(conn, splits)
            if start is not None and closed_from is not None:
                # A split learnt late: its new contracts are read from its
                # effective date, not from the window's start.
                start = min(start, closed_from)
            added = self._classes_without_contracts(conn)
            seen = self._seen_in_chains(conn, start, splits, added)
            options, unknown = option_rows(seen)
            if unknown:
                logger.info("%s: %d chain contracts of an unknown root left out", self.name, unknown)
            rows += options
            stored = self._stored_versions(conn, start)
        new = not_stored(rows, stored)
        logger.info("%s: %d contracts, %d new", self.name, len(rows), len(new))
        yield pd.DataFrame(new, columns=self.table.column_names)
        check_adjusted_roots(seen, self.name)
        # A class read from its first snapshot is checked from there too.
        check_splits([s for s in splits if start is None or s.effective >= start or s.root in added], None, self.name)

    def _splits(self, conn: psycopg.Connection, today: date) -> List[Split]:
        """The splits in effect of the option classes, since their terms are
        asserted."""
        if conn.execute("SELECT to_regclass(%s)", (".".join(self.splits),)).fetchone()[0] is None:
            return []
        roots = [p.trading_class for p in PRODUCTS.values() if p.sec_type == "OPT"]
        found = conn.execute(
            sql.SQL("SELECT ticker, date, ratio FROM {}.{} WHERE ticker = ANY(%s) AND date <= %s AND ratio <> 1 "
                    "ORDER BY ticker, date").format(*map(sql.Identifier, self.splits)), (roots, today),
        ).fetchall()
        return [Split(*row) for row in found if row[1] > PRODUCTS[row[0]].valid_from]

    def _close_at_splits(self, conn: psycopg.Connection, splits: Sequence[Split]) -> Optional[date]:
        """Closes, the day before each split, the versions that run over it.
        Returns the earliest split that closed any. Doing it twice changes
        nothing."""
        if not splits or conn.execute("SELECT to_regclass(%s)", (self.table.qualified,)).fetchone()[0] is None:
            return None
        closed_from = None
        for split in splits:
            closed = conn.execute(
                sql.SQL("UPDATE {}.{} SET valid_to = %s WHERE trading_class = %s AND sec_type = 'OPT' "
                        "AND origin = 'chain' AND valid_from < %s AND valid_to >= %s").format(
                            sql.Identifier(self.table.schema), sql.Identifier(self.table.name)),
                (split.effective - timedelta(days=1), split.root, split.effective, split.effective),
            ).rowcount
            if closed:
                logger.warning("%s: %s split %g for 1 on %s: %d contracts closed the day before",
                               self.name, split.root, split.ratio, split.effective, closed)
                closed_from = min(closed_from or split.effective, split.effective)
        return closed_from

    def _classes_without_contracts(self, conn: psycopg.Connection) -> List[str]:
        """The option classes with no contract stored: their terms were just
        added, or no chain showed them yet."""
        classes = {p.trading_class for p in PRODUCTS.values() if p.sec_type == "OPT"}
        if conn.execute("SELECT to_regclass(%s)", (self.table.qualified,)).fetchone()[0] is None:
            return sorted(classes)
        stored = conn.execute(sql.SQL("SELECT DISTINCT trading_class FROM {}.{} WHERE sec_type = 'OPT'").format(
            sql.Identifier(self.table.schema), sql.Identifier(self.table.name))).fetchall()
        return sorted(classes - {r[0] for r in stored})

    def _seen_in_chains(self, conn: psycopg.Connection, start: Optional[date],
                        splits: Sequence[Split] = (), whole: Sequence[str] = ()) -> pd.DataFrame:
        """The contracts of the chains from `start`, or of every stored chain
        for the roots of `whole`, and the first day each was seen, separately between two splits of its root; `until` is the
        split that ends it, None after the last."""
        columns = ["root", "expiry", "option_type", "strike", "until", "first_seen"]
        if conn.execute("SELECT to_regclass(%s)", (".".join(self.chain),)).fetchone()[0] is None:
            return pd.DataFrame(columns=columns)
        # (root, from, until): the periods that a split ends.
        ended, previous = [], {}
        for split in splits:
            ended.append((split.root, previous.get(split.root, date.min), split.effective))
            previous[split.root] = split.effective
        where, bounds = sql.SQL(""), []
        if start:
            where, bounds = sql.SQL("WHERE c.date >= %s"), [start]
            if whole:  # an OR, so a scan of the whole table: only when needed
                where, bounds = sql.SQL("WHERE c.date >= %s OR c.root = ANY(%s)"), [start, list(whole)]
        query = sql.SQL(
            "SELECT c.root, c.expiry, c.option_type, c.strike, p.until, MIN(c.date) FROM {}.{} c "
            "LEFT JOIN unnest(%s::text[], %s::date[], %s::date[]) AS p(root, since, until) "
            "ON p.root = c.root AND c.date >= p.since AND c.date < p.until {} "
            "GROUP BY c.root, c.expiry, c.option_type, c.strike, p.until"
        ).format(sql.Identifier(self.chain[0]), sql.Identifier(self.chain[1]), where)
        params = [list(column) for column in zip(*ended)] if ended else [[], [], []]
        return pd.DataFrame(conn.execute(query, (*params, *bounds)).fetchall(), columns=columns)

    def _stored_versions(self, conn: psycopg.Connection, start: Optional[date]) -> Dict[str, List[Tuple[date, date]]]:
        """The stored versions (valid_from, valid_to) per key that the frame
        could repeat: every one on a full run, else those still valid at the
        window's start (a snapshot of that day or later only shows contracts
        expiring then or later)."""
        target = sql.SQL("{}.{}").format(sql.Identifier(self.table.schema), sql.Identifier(self.table.name))
        if conn.execute("SELECT to_regclass(%s)", (self.table.qualified,)).fetchone()[0] is None:
            return {}
        query = sql.SQL("SELECT contract_key, valid_from, COALESCE(valid_to, DATE '9999-12-31') FROM {}").format(target)
        if start is not None:
            query += sql.SQL(" WHERE sec_type = 'FUT' OR valid_to >= %s OR valid_to IS NULL")
        versions: Dict[str, List[Tuple[date, date]]] = {}
        for key, first, last in conn.execute(query, (start,) if start else ()):
            versions.setdefault(key, []).append((first, last))
        return versions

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
