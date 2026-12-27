"""The sector of each S&P 500 member, as it was classified at the time.

A strategy that ranks within sectors, or neutralises them, needs the sector a
stock had on the day, not today's: Alphabet was in Information Technology
until 2018-09-21 and is in Communication Services since. Two classifications,
told apart by `scheme`. `sic` is committed with this repository; `gics` is
built on the server and stays there (below):

| `scheme` | what it is                                  | `sector`        | `industry`     | starts     |
|----------|---------------------------------------------|-----------------|----------------|------------|
| `gics`   | the GICS sector the index itself uses       | 11 sectors (10 before 2016-09-19) | NULL | 2007-03-06 |
| `sic`    | the SIC code of the company's annual report | Fama-French 12  | Fama-French 49 | 1996-01-02 |

    SELECT ticker, sector FROM prices.sp500_sectors
    WHERE scheme = 'gics' AND valid_from <= :d AND (valid_to IS NULL OR valid_to > :d)

**One row per spell, and no hole.** For each scheme the rows of a ticker cover
each of its stays in `prices.sp500_membership` exactly, from its first day to
the day before `valid_to`. Where the sources say nothing, the row has
`sector` NULL and `evidence` `unknown`: today's sector is never carried back
in its place. docs/sources.md has the coverage by year.

**`evidence`** says what dates `valid_from`:

| `evidence`      | `valid_from` is                                                        |
|-----------------|------------------------------------------------------------------------|
| `entry`         | the first day of the stay; the article listed the stock within 92 days |
| `first-seen`    | the first revision of the article that shows this sector               |
| `gics-revision` | the day the index applied a revision of the GICS structure             |
| `filing`        | the day the 10-K was filed, or the first day of the stay when the last one filed before it is in force |
| `unknown`       | the start of a spell without a sector                                  |

`source` is where the value was read: the revision of the article
(`https://en.wikipedia.org/w/index.php?oldid=<n>`) or the accession number of
the filing.

**Origin of `gics`.** The history of the English Wikipedia article "List of
S&P 500 companies", the last revision of each day: its GICS sector column
since 2008-01-18, and the sub-industry it gave before that, each of which
belongs to one sector. The article lags the index by days or weeks, so a
sector is dated by the revision that first shows it: late, never early. The
exceptions are the three revisions of the GICS structure, whose day in the
S&P 500 is known (below). Text under CC BY-SA 4.0, to be credited and shared
alike; GICS itself belongs to MSCI and S&P Dow Jones Indices, so this stays
on the server (docs/sources.md, "Terms of use").

| the index applied it on | what moved                                                       |
|-------------------------|------------------------------------------------------------------|
| 2016-09-19              | Financials -> Real Estate (but for mortgage REITs)               |
| 2018-09-24              | Telecommunication Services renamed Communication Services, with the media and internet companies of Consumer Discretionary and Information Technology; online marketplaces to Consumer Discretionary |
| 2023-03-20              | payment companies to Financials, payroll to Industrials, general merchandise and dollar stores to Consumer Staples |

Each took effect after the close of the Friday before (prospectus supplements
of the Select Sector SPDR and SPDR Series trusts on EDGAR: 0001193125-16-698468,
0001193125-18-196887, 0001193125-23-073655).

**Origin of `sic`.** The header of each 10-K on EDGAR carries the SIC code the
company had when it filed: it is a point-in-time record, unlike
`fundamentals.sec_filings.sic`, which is today's. Mapped to industries with
the definitions of Kenneth French's data library. Public domain. A code holds
from the day of the filing to the next 10-K that shows another.

**What can be wrong.**

- An editor's mistake in the article is undone when it was reverted within a
  year (General Electric in Energy for three months of 2014). One that was
  there from the stock's first revision is kept: Dr Pepper (KDP) is in
  Financials until 2009-08-25, Cephalon in Telecommunication Services until
  2010-07-21.
- SIC is the SEC's, and coarse: Mastercard is 7389, "business services", so
  `Other` in the twelve industries. The two schemes do not agree by design.
- The CIK of a stay is that of its last years (`sp500-delistings`): before a
  change of registrant the SIC is unknown (Alphabet before 2016), and so it
  is for the members of the 1990s whose company no free list names.

**Two files, one published.** scripts/refresh_sp500_sectors.py regenerates
both, after refresh_sp500_membership.py and refresh_sp500_ciks.py:

- `sic`: data/sp500_sic_sectors.csv, committed.
- `gics`: `REFERENCE_DIR`/sp500_gics_sectors.csv (data/reference by default),
  **never committed**: this repository is public, the classification is MSCI's
  and S&P's, and the text it was read from is CC BY-SA. Without it a run
  writes `sic` alone, says so in its log, and leaves the `gics` rows of the
  table as they are.

A run replaces each scheme it has a file for as a whole, so that a corrected
date leaves no old row behind.
"""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Dict, Optional

import pandas as pd

from ..config import DATA_DIR, REFERENCE_DIR
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode
from . import sp500_membership

log = logging.getLogger(__name__)

#: The file of each scheme. GICS_FILE is not in the repository.
SIC_FILE = DATA_DIR / "sp500_sic_sectors.csv"
GICS_FILE = REFERENCE_DIR / "sp500_gics_sectors.csv"

GICS_SECTORS = (
    "Communication Services", "Consumer Discretionary", "Consumer Staples", "Energy", "Financials", "Health Care",
    "Industrials", "Information Technology", "Materials", "Real Estate", "Telecommunication Services", "Utilities",
)
UNKNOWN = "unknown"


def read(path: Path) -> pd.DataFrame:
    """The spells of one file."""
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    for column in ("valid_from", "valid_to", "as_of"):
        dates = pd.to_datetime(frame[column].where(frame[column] != "", None))
        frame[column] = dates.dt.date.astype(object).where(dates.notna(), None)
    for column in ("sector", "industry", "sic", "source"):
        frame[column] = frame[column].where(frame[column] != "", None)
    return frame


def load() -> pd.DataFrame:
    """The schemes there is a file for: `sic` always, `gics` on the server."""
    frames = [read(SIC_FILE)]
    if GICS_FILE.exists():
        gics = read(GICS_FILE)
        # The file is on the server: a stay withdrawn from the membership by a
        # commit (CCEP, #109) is still in it until its next refresh there.
        members = set(sp500_membership.load()["ticker"])
        frames.insert(0, gics[gics["ticker"].isin(members)])
    else:
        log.warning("%s does not exist: the gics sectors are not written, those of the table stay", GICS_FILE)
    return pd.concat(frames, ignore_index=True)


def sectors_on(frame: pd.DataFrame, scheme: str, day: date) -> Dict[str, Optional[str]]:
    """{ticker: its sector, None if unknown} of the members on `day`."""
    inside = (
        (frame["scheme"] == scheme)
        & (frame["valid_from"] <= day)
        & frame["valid_to"].map(lambda d: d is None or d > day)
    )
    return dict(frame.loc[inside, ["ticker", "sector"]].itertuples(index=False, name=None))


class SP500Sectors(Source):
    name = "sp500-sectors"
    description = "Sector of each S&P 500 member as classified at the time: GICS since 2007, SIC (Fama-French) since 1996"
    write_mode = WriteMode.SNAPSHOT
    # The files only change by hand; a weekly run re-asserts them,
    # after sp500-membership's.
    schedule = "20 6 * * 1"
    lookback_days = 0

    table = TableSpec(
        schema="prices",
        name="sp500_sectors",
        columns=(
            Column("scheme", "TEXT", nullable=False),
            Column("ticker", "TEXT", nullable=False),
            Column("valid_from", "DATE", nullable=False),
            Column("valid_to", "DATE"),
            Column("sector", "TEXT"),
            Column("industry", "TEXT"),
            Column("sic", "TEXT"),
            Column("evidence", "TEXT", nullable=False),
            Column("source", "TEXT"),
            Column("as_of", "DATE", nullable=False),
        ),
        primary_key=("scheme", "ticker", "valid_from"),
        indexes=(("scheme", "valid_from"),),
        snapshot_key=("scheme",),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        return load()
