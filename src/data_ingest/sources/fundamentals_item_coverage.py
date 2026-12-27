"""Which share of the S&P 500 has each accounting item, year by year.

Computed from `fundamentals.items` (`fundamentals-items`) and
`prices.sp500_membership` into `fundamentals.item_coverage`: one row per
(year, item). A signal reads it to know from when it can run: a value signal
on book equity is not meaningful in a year where a third of the index has
none.

**Method.** For each year, from the year of the first filing stored to the
current one, the day measured (`as_of`) is December 31st, or today for the
current year. On that day:

- `members` is the number of tickers in the index (point in time, from the
  membership's latest `as_of`); a company with two listed share classes
  counts twice, as it does in the index's list;
- `members_with_facts`: those whose ticker belongs to a company of
  `fundamentals.items`: the company of its stay (`sp500-ciks`), or, for a
  stay still open or without a CIK, the one that has its symbol in `tickers`;
- `members_with_item`: those with a row of the item **filed on or before
  the day** for a period ended within `FRESH_DAYS` (18 months) of it: what a
  backtest could have read that day, and recent enough to use;
- `members_with_annual`: the same, restricted to a fiscal year's figure: a
  duration of 350 to 380 days for a flow, a balance sheet from a 10-K for an
  instant. This is what the annual signals (Fama-French book-to-market,
  Novy-Marx gross profitability) need.

`share` and `share_annual` divide by `members`, not by `members_with_facts`:
the question is how much of the index a signal can see.

What can be wrong:

- **The past members have facts once `sec-fundamentals --full` has fetched
  them** (#60): before that run the share of the early years is that of the
  survivors. It measures what the stored data covers, not what EDGAR has;
  `members_with_facts` separates the two causes.
- **A company that changed registrant during its stay** (Alphabet for Google
  in 2015) is matched on its last CIK: its earlier filings are not counted.
- **A year's figure for the year's end.** A company that stopped filing in
  the year still counts as having the item until its last figure is older
  than `FRESH_DAYS`.

Recomputed whole after each run of its inputs; small (a few hundred rows).
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Dict, Iterable, Iterator, List, Optional, Set

import pandas as pd

from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode
from .fundamentals_items import ITEMS, FundamentalsItems
from .sp500_ciks import load_ciks

logger = logging.getLogger("data_ingest.fundamentals_item_coverage")

#: A figure counts on a day if its period ended within this many days.
FRESH_DAYS = 548
#: A flow figure of this many days is a fiscal year (52 or 53 weeks).
ANNUAL_DAYS = (350, 380)


def measure_days(first_year: int, today: date) -> List[date]:
    """December 31st of each year from `first_year`, today for the current one."""
    return [min(date(year, 12, 31), today) for year in range(first_year, today.year + 1)]


def companies_of(membership: pd.DataFrame, items: pd.DataFrame, ciks: Optional[pd.DataFrame]) -> List[Set[int]]:
    """The companies of `items` each stay may be, in the order of `membership`."""
    by_ticker: Dict[str, Set[int]] = {}
    for cik, tickers in items[["cik", "tickers"]].drop_duplicates().itertuples(index=False):
        for ticker in str(tickers).split():
            by_ticker.setdefault(ticker, set()).add(int(cik))
    stored = set(items["cik"])
    of_stay = {} if ciks is None else {(r.ticker, r.date_added): int(r.cik) for r in ciks[ciks["cik"].notna()].itertuples()}
    found = []
    for stay in membership.itertuples(index=False):
        cik = of_stay.get((stay.ticker, stay.date_added))
        still_in = stay.date_removed is None or pd.isna(stay.date_removed)
        companies = {cik} & stored
        if cik is None or still_in:
            companies |= by_ticker.get(stay.ticker, set())
        found.append(companies)
    return found


def compute_coverage(membership: pd.DataFrame, items: pd.DataFrame, days: Iterable[date],
                     ciks: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """Coverage rows (without `computed_at`) for each day and item.

    `membership`: ticker, date_added, date_removed (None for a member today).
    `items`: cik, tickers, item, period_end, duration_days, form, filed.
    `ciks`: ticker, date_added, cik (`sp500_ciks.load_ciks`).
    """
    companies = pd.Series(companies_of(membership, items, ciks), index=membership.index, dtype=object)

    flow = items["duration_days"] > 0
    annual = (flow & items["duration_days"].between(*ANNUAL_DAYS)) | (
        ~flow & items["form"].astype(str).str.startswith("10-K"))

    rows = []
    for day in days:
        inside = (membership["date_added"] <= day) & membership["date_removed"].map(lambda d: d is None or pd.isna(d) or d > day)
        members = int(inside.sum())
        member_companies = companies[inside].tolist()
        with_facts = sum(map(bool, member_companies))
        known = (items["filed"] <= day) & (items["period_end"] >= day - timedelta(days=FRESH_DAYS))
        for item in ITEMS:
            of_item = known & (items["item"] == item)
            having = set(items.loc[of_item, "cik"])
            having_annual = set(items.loc[of_item & annual, "cik"])
            n_item = sum(not having.isdisjoint(c) for c in member_companies)
            n_annual = sum(not having_annual.isdisjoint(c) for c in member_companies)
            rows.append({
                "year": day.year,
                "item": item,
                "as_of": day,
                "members": members,
                "members_with_facts": with_facts,
                "members_with_item": n_item,
                "share": n_item / members if members else None,
                "members_with_annual": n_annual,
                "share_annual": n_annual / members if members else None,
            })
    return pd.DataFrame(rows)


class FundamentalsItemCoverage(Source):
    name = "fundamentals-item-coverage"
    description = "Share of S&P 500 members with each accounting item, per year (point in time)"
    write_mode = WriteMode.UPSERT
    inputs = ("fundamentals-items", "sp500-membership")
    lookback_days = 0
    coverage = ()  # one row per year, not a series that grows by day
    #: The tables it reads, test schemas in the tests.
    items_table = FundamentalsItems.table.qualified
    membership_table = "prices.sp500_membership"

    table = TableSpec(
        schema="fundamentals",
        name="item_coverage",
        columns=(
            Column("year", "INTEGER", nullable=False),
            Column("item", "TEXT", nullable=False),
            Column("as_of", "DATE", nullable=False),
            Column("members", "INTEGER", nullable=False),
            Column("members_with_facts", "INTEGER", nullable=False),
            Column("members_with_item", "INTEGER", nullable=False),
            Column("share", "DOUBLE PRECISION"),
            Column("members_with_annual", "INTEGER", nullable=False),
            Column("share_annual", "DOUBLE PRECISION"),
            Column("computed_at", "TIMESTAMPTZ", nullable=False),
        ),
        primary_key=("year", "item"),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        raise NotImplementedError("fundamentals-item-coverage reads the database: see frames")

    def frames(self, db, window: Window) -> Iterator[pd.DataFrame]:
        items_table, membership_table = self.items_table, self.membership_table
        with db.connect() as conn:
            for table in (items_table, membership_table):
                if conn.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0] is None:
                    logger.warning("%s: %s does not exist yet", self.name, table)
                    return
            membership = pd.DataFrame(conn.execute(
                f"SELECT ticker, date_added, date_removed FROM {membership_table} "
                f"WHERE as_of = (SELECT MAX(as_of) FROM {membership_table})"
            ).fetchall(), columns=["ticker", "date_added", "date_removed"])
            # The first filing of each figure is all the measure needs.
            items = pd.DataFrame(conn.execute(
                f"SELECT cik, tickers, item, period_end, duration_days, form, MIN(filed) "
                f"FROM {items_table} GROUP BY cik, tickers, item, period_end, duration_days, form"
            ).fetchall(), columns=["cik", "tickers", "item", "period_end", "duration_days", "form", "filed"])
        if items.empty or membership.empty:
            logger.warning("%s: nothing to measure", self.name)
            return
        days = measure_days(min(items["filed"]).year, datetime.now(timezone.utc).date())
        frame = compute_coverage(membership, items, days, load_ciks())
        frame["computed_at"] = datetime.now(timezone.utc)
        logger.info("%s: %d years x %d items", self.name, len(days), len(ITEMS))
        yield frame[self.table.column_names]
