"""Daily prices of every US Treasury security, from TreasuryDirect's FedInvest
historical prices: bills, notes, bonds, TIPS and floating-rate notes, one row
per CUSIP and day since 30 May 2008.

**What the prices are.** The Treasury prices the special securities it sells
to federal accounts from the market's; the file says they "apply only to
market-based Treasury special securities". They are reference prices, not
trades, and no quote time is given. All are per 100 of face value, without
accrued interest; a TIPS is not multiplied by its index ratio.

- `buy` and `sell`: the two prices of the day, for settlement the same day.
  `buy` is never below `sell`. It is missing for what a federal account can no
  longer buy, a security close to its maturity.
- `end_of_day`: for settlement **the next business day**. The site does not say
  so; it was read off the bills, on five Fridays (June 2012, June 2018, June and
  November 2025, December 2026). The median discount rate of the twelve bills
  nearest maturity (beyond five days) is the same within 2 bp at `end_of_day`
  counted from the Monday and at `sell` counted from the Friday. Counted from
  the Friday, `end_of_day` gives up to 50 bp less.

**Missing is NULL.** The file writes a price it does not have as 0.

**The end-of-day price comes later.** On Saturday 26 December 2026 the file of
Thursday the 24th still had none, where those of the days before had them all.
A run therefore looks back several days, and writes over the rows it had.

**The first months have prices only.** Until 29 August 2008 at least, and no
longer on 5 September, the file has neither type, coupon nor maturity: they
are NULL here. `rates.treasury_auctions` has them, by CUSIP, except for the
bills, which it leaves out: those months' bills have prices and nothing else.

**A day without a file** (a weekend, a holiday of the bond market) is an empty
answer, and gives no row. The log names each weekday without one, as a
warning: only a reader can tell a holiday from a file the site failed to give.
A week of weekdays without any is an error: the site has changed.

**Manual** (`schedule = None`, no Airflow DAG). Whether to read this site every
day is a decision to take, see docs/sources.md. A day took 4.5 seconds on
26 December 2026, the pause included (44 days in 3 min 20 s), so the whole
history, about 4,850 weekdays, is some six hours of requests. Each day is
written in its own transaction: a run that stops keeps what it wrote. Start it
again with `--since` and the last day in its log: without it, a run starts from
the latest day stored, whatever is missing before.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import TYPE_CHECKING, Iterator, Optional

import pandas as pd

from ._treasurydirect import FedInvest, parse_prices
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

if TYPE_CHECKING:
    from ..core.database import Database

logger = logging.getLogger("data_ingest.treasury_prices")

#: The first day with a file: 28 and 29 May 2008 have none, nor do the
#: earlier days that were tried (2 January, 1, 15 and 23 May).
FIRST_DAY = date(2008, 5, 30)
#: The bond market never closes for a week.
MAX_EMPTY_WEEKDAYS = 5


class TreasuryPrices(Source):
    name = "treasury-prices"
    description = "Daily prices of every US Treasury security (TreasuryDirect FedInvest)"
    write_mode = WriteMode.UPSERT
    schedule = None
    lookback_days = 7
    catch_up_on = "date"

    table = TableSpec(
        schema="rates",
        name="treasury_prices",
        columns=(
            Column("date", "DATE", nullable=False),
            Column("cusip", "TEXT", nullable=False),
            Column("security_type", "TEXT"),
            Column("coupon", "DOUBLE PRECISION"),
            Column("maturity", "DATE"),
            Column("call_date", "DATE"),
            Column("buy", "DOUBLE PRECISION"),
            Column("sell", "DOUBLE PRECISION"),
            Column("end_of_day", "DOUBLE PRECISION"),
        ),
        primary_key=("date", "cusip"),
        indexes=(("cusip", "date"),),
    )

    def days(self, window: Window, client: Optional[FedInvest] = None) -> Iterator[pd.DataFrame]:
        """One frame per day of the window that has a file."""
        client = client or FedInvest()
        day = FIRST_DAY if window.full or window.start is None else max(window.start, FIRST_DAY)
        end = min(window.end or date.today(), date.today())
        empty = 0
        while day <= end:
            if day.weekday() < 5:
                rows = parse_prices(client.day(day), day)
                if rows:
                    empty = 0
                    frame = pd.DataFrame(rows, columns=self.table.column_names)
                    logger.info("treasury-prices: %s, %d securities, %d without an end-of-day price",
                                day, len(frame), frame["end_of_day"].isna().sum())
                    yield frame
                else:
                    empty += 1
                    logger.warning("treasury-prices: %s has no file", day)
                    if empty >= MAX_EMPTY_WEEKDAYS:
                        raise ValueError(f"treasury-prices: {empty} weekdays without a file up to {day}")
            day += timedelta(days=1)

    def frames(self, db: "Database", window: Window) -> Iterator[pd.DataFrame]:
        return self.days(window)

    def fetch(self, window: Window) -> pd.DataFrame:
        frames = list(self.days(window))
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=self.table.column_names)
