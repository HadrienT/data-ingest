"""The product specifications of the listed derivatives: one row per trading
class and per version of its terms, in `refdata.products`.

The values are written in `_derivatives.py` (`PRODUCTS`), with where each
comes from; this source only stores them, so that quant-trading reads them
from the database like the rest of the reference data (its ADR-011) and its
own `products/specs.py` stays a cross-check. Origin: the exchanges' contract
specifications (CME, Cboe, OCC); no licence beyond theirs on facts. What can
be wrong: a value copied wrong, or an exchange changing a term without this
file following, which is why quant-trading checks every contract against its
own copy and refuses a disagreement.

Write mode: snapshot per trading class, so the stored versions of a class are
exactly those in the code: a corrected `valid_from` replaces the old row
rather than leaving two. No two versions of a class may be valid on the same
day (an exclusion constraint).
"""

from __future__ import annotations

import pandas as pd
import psycopg

from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode
from ._derivatives import PRODUCTS, ensure_no_overlap


class DerivativeProducts(Source):
    name = "derivative-products"
    description = "Product specifications of the index futures, index and equity options (refdata)"
    write_mode = WriteMode.SNAPSHOT
    schedule = "0 5 * * 1"
    lookback_days = 0
    coverage = ()  # dated by validity, not by how far the data goes

    table = TableSpec(
        schema="refdata",
        name="products",
        columns=(
            Column("trading_class", "TEXT", nullable=False),
            Column("valid_from", "DATE", nullable=False),
            Column("valid_to", "DATE"),  # last day valid, NULL while current
            Column("sec_type", "TEXT", nullable=False),  # FUT, OPT
            Column("symbol", "TEXT", nullable=False),  # the underlying
            Column("exchange", "TEXT", nullable=False),
            Column("currency", "TEXT", nullable=False),
            Column("multiplier", "NUMERIC", nullable=False),
            Column("tick_size", "NUMERIC", nullable=False),
            Column("tick_threshold", "NUMERIC"),
            Column("tick_above", "NUMERIC"),
            Column("exercise_style", "TEXT"),
            Column("settlement_type", "TEXT", nullable=False),
            Column("settlement_time", "TEXT"),
            Column("timezone", "TEXT", nullable=False),
            Column("deliverable", "TEXT", nullable=False),
            Column("note", "TEXT"),
        ),
        primary_key=("trading_class", "valid_from"),
        snapshot_key=("trading_class",),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        rows = [{
            "trading_class": p.trading_class, "valid_from": p.valid_from, "valid_to": p.valid_to,
            "sec_type": p.sec_type, "symbol": p.symbol, "exchange": p.exchange, "currency": "USD",
            "multiplier": p.multiplier, "tick_size": p.tick_size, "tick_threshold": p.tick_threshold,
            "tick_above": p.tick_above, "exercise_style": p.exercise_style,
            "settlement_type": p.settlement_type, "settlement_time": p.settlement_time,
            "timezone": p.timezone, "deliverable": p.deliverable, "note": p.note or None,
        } for p in PRODUCTS.values()]
        return pd.DataFrame(rows, columns=self.table.column_names)

    def ensure_companions(self, conn: psycopg.Connection) -> None:
        ensure_no_overlap(conn, self.table.schema, self.table.name, ("trading_class",))
