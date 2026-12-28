"""Which company each stay of the S&P 500 membership is: its SEC number (CIK).

A ticker is a symbol of its time: `DOW` was the Dow Chemical of before 2017
and is another registrant since 2019. What is stored per company (the
`fundamentals` tables) is keyed on `cik`, so the figures a backtest may read
for a member on a day are those of the CIK of its stay on that day:

    SELECT m.ticker, i.value
    FROM prices.sp500_membership m
    JOIN prices.sp500_ciks c USING (ticker, date_added)
    JOIN fundamentals.items i ON i.cik = c.cik
    WHERE m.as_of = (SELECT MAX(as_of) FROM prices.sp500_membership)
      AND m.date_added <= :d AND (m.date_removed IS NULL OR m.date_removed > :d)
      AND i.filed <= :d AND i.item = 'book_equity' ...

One row per stay, keyed like it on (`ticker`, `date_added`). `cik` is NULL
when the company could not be identified; `cik_source` says how it was found.
The committed file and the method are scripts/refresh_sp500_ciks.py's.

**What can be wrong.** The CIK is the one of the last years of the stay: a
company that changed registrant during it (Alphabet for Google in 2015) has
its earlier filings under another CIK, which is not here. One found by name or
by full-text search can be the wrong company: 18 were, and gave way on
2026-12-27 to the name the company had in a list of the time.
"""

from __future__ import annotations

import pandas as pd

from ..config import DATA_DIR
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode
from . import sp500_membership

CIKS_FILE = DATA_DIR / "sp500_ciks.csv"


def load_ciks() -> pd.DataFrame:
    """(ticker, date_added) -> cik, cik_source, from the committed file."""
    frame = pd.read_csv(CIKS_FILE, dtype={"ticker": str, "date_added": str, "cik": "Int64", "cik_source": str})
    frame["date_added"] = pd.to_datetime(frame["date_added"]).dt.date
    return frame


class Sp500Ciks(Source):
    name = "sp500-ciks"
    description = "SEC company number (CIK) of each stay in the S&P 500, to join a past member to its filings"
    write_mode = WriteMode.UPSERT
    # The file only changes through a commit; after sp500-membership's run.
    schedule = "15 6 * * 1"
    lookback_days = 0

    table = TableSpec(
        schema="prices",
        name="sp500_ciks",
        columns=(
            Column("ticker", "TEXT", nullable=False),
            Column("date_added", "DATE", nullable=False),
            Column("cik", "INTEGER"),
            Column("cik_source", "TEXT", nullable=False),
        ),
        primary_key=("ticker", "date_added"),
        indexes=(("cik",),),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        return load_ciks()

    def after_write(self, cur, frame: pd.DataFrame) -> None:
        sp500_membership.delete_other_stays(cur, self.table, frame)
