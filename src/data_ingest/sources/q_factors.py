"""The q-factors of Hou, Xue and Zhang, daily and monthly, from global-q.org.

The factors of the q-factor model (Hou, Xue and Zhang 2015) and of its
augmented q5 version with the expected growth factor (Hou, Mo, Xue and Zhang
2021): what a backtest regresses a strategy on next to the Fama-French
factors (`french-factors`), for attribution and replication tests.

**Origin.** The authors' data library, https://global-q.org/factors.html,
"q5 factors" files, as CSV:

| frequency | file                         | `date`                       |
|-----------|------------------------------|------------------------------|
| `daily`   | `q5_factors_daily_<YYYY>.csv`   | the trading day           |
| `monthly` | `q5_factors_monthly_<YYYY>.csv` | the month's last calendar day |

The files carry the release in their name (`_2025` holds the sample through
December 2025), so the URLs are read from the factors page at each run
rather than written here: a new release is a new file name.

| factor  | what it is                                   |
|---------|----------------------------------------------|
| `R_F`   | one-month Treasury bill rate                 |
| `R_MKT` | market excess return                         |
| `R_ME`  | size                                         |
| `R_IA`  | investment (investment-to-assets)            |
| `R_ROE` | profitability (return on equity)             |
| `R_EG`  | expected growth (the fifth factor of q5)     |

The names are the files' own. **`value` is in percent, as published**: 0.08
is 0.08 %. A monthly row is the month's return, read from the monthly file,
not compounded from the daily one here. The weekly, quarterly and annual
files and the benchmark portfolios are not stored.

**Licence.** The library publishes no terms of use and no licence (read on
2026-12-15: the site's pages, the July 2026 release notes and technical
document state none). The files are offered for download for research; the
data stays on this machine on the same basis as the French factors (see
"Terms of use" in docs/sources.md): personal research use, never
redistributed.

**Method.** VERSIONED, like `french-factors`: the library is rebuilt from
CRSP once a year (the July 2026 release moved to the new CRSP CIZ format and
revised the delisting adjustment, which moves past values), so a run stores
the values that differ from the last ones held, with `observed_at`, and
`factors.q_factors_latest` is the current vintage. A window means nothing
here: each file is the whole history since January 1967.

**What can be wrong.**

- The library is updated about once a year, with the sample ending in the
  previous December: the series stop up to 15 months before today.
- The page's layout is scraped for the file names: if it renames the files
  (no longer `q5_factors_<frequency>_<year>.csv`), the run fails rather than
  read an old file; if it keeps serving last year's file while it lists a
  new one, the newest listed year wins.
- The q-factor `R_MKT` and `R_F` are not the Fama-French `Mkt-RF` and `RF`
  (different universes and bill series): do not mix the factors of one
  regression across the two tables.
- A missing value would be a missing row; the files had none in the 2025
  release.
"""

from __future__ import annotations

import calendar
import io
import logging
import re
from datetime import date
from typing import Dict

import pandas as pd
import requests

from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.q_factors")

FACTORS_PAGE = "https://global-q.org/factors.html"
SITE = "https://global-q.org"
FREQUENCIES = ("daily", "monthly")
_FILE = re.compile(r'href="([^"]*/q5_factors_(daily|monthly)_(\d{4})\.csv)"')

_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; data-ingest; +https://github.com/HadrienT/data-ingest)"}
_TIMEOUT_S = 120


def file_urls(page: str) -> Dict[str, str]:
    """{frequency: URL of its newest file} from the factors page's HTML."""
    newest: Dict[str, tuple] = {}
    for href, frequency, year in _FILE.findall(page):
        if frequency not in newest or int(year) > newest[frequency][0]:
            url = href if href.startswith("http") else SITE + href
            newest[frequency] = (int(year), url)
    missing = [f for f in FREQUENCIES if f not in newest]
    if missing:
        raise ValueError(f"no q5 factor file for {', '.join(missing)} on {FACTORS_PAGE}")
    return {frequency: url for frequency, (_, url) in newest.items()}


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def parse_factors(text: str, frequency: str) -> pd.DataFrame:
    """The long rows of one file: `date,R_F,...` for the daily one,
    `year,month,R_F,...` for the monthly one."""
    raw = pd.read_csv(io.StringIO(text))
    raw.columns = [str(c).strip() for c in raw.columns]
    if frequency == "daily":
        if "date" not in raw.columns:
            raise ValueError("daily q5 file: no 'date' column")
        dates = pd.to_datetime(raw["date"], format="%Y-%m-%d").dt.date
    elif frequency == "monthly":
        if not {"year", "month"} <= set(raw.columns):
            raise ValueError("monthly q5 file: no 'year' and 'month' columns")
        dates = [_month_end(int(y), int(m)) for y, m in zip(raw["year"], raw["month"])]
    else:
        raise ValueError(f"unknown frequency {frequency!r}")
    factors = [c for c in raw.columns if c.startswith("R_")]
    if not factors:
        raise ValueError(f"{frequency} q5 file: no factor column")

    wide = raw[factors].apply(pd.to_numeric, errors="coerce")
    wide.insert(0, "date", list(dates))
    long = wide.melt(id_vars="date", var_name="factor", value_name="value").dropna(subset=["value"])
    long.insert(0, "frequency", frequency)
    long["value"] = long["value"].astype(float)
    return long[["frequency", "factor", "date", "value"]].reset_index(drop=True)


def _get(url: str) -> str:
    response = requests.get(url, headers=_HEADERS, timeout=_TIMEOUT_S)
    response.raise_for_status()
    return response.text


def download() -> Dict[str, str]:
    """{frequency: the CSV text of its newest file}."""
    urls = file_urls(_get(FACTORS_PAGE))
    logger.info("q5 files: %s", ", ".join(sorted(urls.values())))
    return {frequency: _get(url) for frequency, url in urls.items()}


class QFactors(Source):
    name = "q-factors"
    description = "Daily and monthly q5 factors of Hou, Xue and Zhang, in percent (global-q.org, revisions kept)"
    write_mode = WriteMode.VERSIONED
    # One release a year, at no fixed date: a weekly look is plenty.
    schedule = "15 9 * * 6"
    lookback_days = 0

    table = TableSpec(
        schema="factors",
        name="q_factors",
        columns=(
            Column("frequency", "TEXT", nullable=False),
            Column("factor", "TEXT", nullable=False),
            Column("date", "DATE", nullable=False),
            Column("value", "DOUBLE PRECISION", nullable=False),
        ),
        primary_key=("frequency", "factor", "date"),
        indexes=(("date",),),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        texts = download()
        frame = pd.concat([parse_factors(texts[f], f) for f in FREQUENCIES], ignore_index=True)
        logger.info("%s q5 factor returns, %s to %s", len(frame), frame["date"].min(), frame["date"].max())
        return frame
