"""Every auction of US Treasury notes, bonds, TIPS and floating-rate notes since
1979, from TreasuryDirect's securities API: the terms of each security and when
it was issued, which the prices of `treasury-prices` do not say.

`rates.treasury_auctions`, one row per CUSIP and issue date: a security sold
again later (`reopening`) has several.

- `term` is what was sold, `original_term` what the security was at first. A
  reopening usually shows it as `9-Year 11-Month` against `10-Year`. Some are
  sold as **another** maturity: the 2-Year note of 2 February 2026 is
  91282CGH8, a 5-Year note of January 2023. Which security is the latest of a
  maturity is therefore read off `term` when it is a whole number of years,
  off `original_term` otherwise.
- `coupon` and `high_yield` are in percent a year. `high_yield` is the yield
  the auction cleared at, a real one for a TIPS, missing for a floating-rate
  note (sold on a margin). `coupon` is missing for a
  floating-rate note.
- `high_price` is the price the auction cleared at, per 100 and without accrued
  interest. A TIPS's is **multiplied by its index ratio**, unlike the prices of
  `treasury-prices`: the two do not compare.
- `dated_date` is the auction's own: on a reopening it can be later than the
  security's first.

**An announced auction is already there**, with no yield, and no coupon when
the security is new: the next run fills them. For a study at a past date, a
row is known from its `auction_date` on.

Bills are left out: there are several a week, and the price files give their
maturity, except in the first three months (see `treasury-prices`).

**Manual** (`schedule = None`), like `treasury-prices`. A run reads the whole
history, four requests and about 19 MB, whatever its window.
"""

from __future__ import annotations

import time

import pandas as pd

from ._treasurydirect import PAUSE_S, auctions, parse_auctions
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

KINDS = ("Note", "Bond", "TIPS", "FRN")


class TreasuryAuctions(Source):
    name = "treasury-auctions"
    description = "Auctions and terms of US Treasury notes, bonds, TIPS and FRNs since 1979 (TreasuryDirect)"
    write_mode = WriteMode.UPSERT
    schedule = None
    coverage = ()  # announced auctions are ahead of the data's last day

    table = TableSpec(
        schema="rates",
        name="treasury_auctions",
        columns=(
            Column("cusip", "TEXT", nullable=False),
            Column("issue_date", "DATE", nullable=False),
            Column("security_type", "TEXT", nullable=False),
            Column("term", "TEXT", nullable=False),
            Column("original_term", "TEXT", nullable=False),
            Column("reopening", "BOOLEAN", nullable=False),
            Column("auction_date", "DATE", nullable=False),
            Column("dated_date", "DATE"),
            Column("maturity", "DATE", nullable=False),
            Column("call_date", "DATE"),
            Column("coupon", "DOUBLE PRECISION"),
            Column("high_yield", "DOUBLE PRECISION"),
            Column("high_price", "DOUBLE PRECISION"),
        ),
        primary_key=("cusip", "issue_date"),
        indexes=(("issue_date",),),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        rows = []
        for position, kind in enumerate(KINDS):
            if position:
                time.sleep(PAUSE_S)
            found = parse_auctions(auctions(kind))
            if not found:
                # Every kind has had auctions for years: an empty answer is a fault.
                raise ValueError(f"treasury-auctions: no {kind} came back")
            rows += found
        return pd.DataFrame(rows, columns=self.table.column_names)
