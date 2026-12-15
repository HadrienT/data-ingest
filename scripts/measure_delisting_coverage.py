"""How many of the S&P 500's exits `sp500-delistings` explains, by period.

    SEC_USER_AGENT="Name email" python scripts/measure_delisting_coverage.py

Runs the source's full fetch against EDGAR (about ten minutes; nothing is
written) and prints, for the stays that ended in each period, the share of
each `status` and, for the delistings, of each `reason`. Counts and shares
only: the figures in docs/sources.md come from it.
"""

from __future__ import annotations

import sys

import pandas as pd

from data_ingest.core.source import Window
from data_ingest.sources.sp500_delistings import Sp500Delistings

PERIODS = [("1996-2000", "1996-01-01", "2001-01-01"), ("2001-2006", "2001-01-01", "2007-01-01"),
           ("2007-2014", "2007-01-01", "2015-01-01"), ("2015-today", "2015-01-01", "2100-01-01")]


def main() -> int:
    frame = Sp500Delistings().fetch(Window.everything())
    removed = pd.to_datetime(frame["date_removed"])
    frame["period"] = None
    for label, start, end in PERIODS:
        frame.loc[(removed >= start) & (removed < end), "period"] = label
    frame["period"] = pd.Categorical(frame["period"], [p[0] for p in PERIODS])

    status = pd.crosstab(frame["period"], frame["status"], margins=True, margins_name="all")
    print("Ended stays by status (counts)\n", status.to_string(), "\n", sep="")
    share = pd.crosstab(frame["period"], frame["status"], normalize="index", margins=True, margins_name="all")
    print("Shares\n", (100 * share).round(1).to_string(), "\n", sep="")
    print("CIK found by\n", pd.crosstab(frame["period"], frame["cik_source"].fillna("none"), margins=True,
                                        margins_name="all").to_string(), "\n", sep="")
    delisted = frame[frame["status"] == "delisted"]
    print("Delistings by reason\n", delisted["reason"].fillna("unknown (no XML)").value_counts().to_string(), sep="")
    lag = (pd.to_datetime(delisted["filed"]) - pd.to_datetime(delisted["date_removed"])).dt.days
    print("\nForm 25 filed minus index exit, days: median", lag.median(),
          "| within 5 days:", int((lag.abs() <= 5).sum()), "of", len(lag))
    return 0


if __name__ == "__main__":
    sys.exit(main())
