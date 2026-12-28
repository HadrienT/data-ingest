"""Regenerate the S&P 500 membership history read by `sp500-membership` —
src/data_ingest/sources/data/sp500_membership.csv.

Run by hand when the index changes, review the diff, commit it:

    python scripts/refresh_sp500_membership.py

A committed file for the same reasons as the constituent lists (see
refresh_index_constituents.py): the history changes only through a reviewed
commit, and the ingestion needs no network.

Sources — free, and reusable:
  1996-01-02 to its last update   github.com/fja05680/sp500 (MIT), file
                                  sp500_ticker_start_end.csv: one row per
                                  stay of a ticker in the index, built from
                                  the daily lists of A. Clenow's "Trading
                                  Evolved" and kept up from Wikipedia
  after that                      English Wikipedia (CC BY-SA), "Historical
                                  components of the S&P 500": the dated
                                  additions and removals
  check                           English Wikipedia, "List of S&P 500
                                  companies": the result must end on exactly
                                  today's members, or nothing is written

A change of symbol is a removal and an addition on the same day, the way the
base file writes it. Wikipedia does not date them: one that happened since
the base file's last update goes in RENAMES with its date: the day it took
effect if known, else the day it was first seen. A rename entered without a
date is dated by the run that first meets it; write that date into RENAMES
then, or every later run would move it to its own day.
"""

from __future__ import annotations

import io
import sys
from datetime import date
from pathlib import Path
from typing import Iterable, Mapping

import pandas as pd
import requests

OUT = Path(__file__).resolve().parents[1] / "src" / "data_ingest" / "sources" / "data" / "sp500_membership.csv"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; data-ingest; +https://github.com/HadrienT/data-ingest)"}

#: The base file is read at one commit: since 2026-12-20 its author rebuilds it
#: with the symbols of the time, and moves its files, so that `master` changes
#: the whole history or answers 404. Moving on is a reviewed change (#108).
BASE_COMMIT = "a2430f2"
BASE = f"https://raw.githubusercontent.com/fja05680/sp500/{BASE_COMMIT}/sp500_ticker_start_end.csv"
#: The same author's rebuilt history, of which HIDDEN was read.
NAMES_COMMIT = "6dbde3d1160add8a45ce407d226929854229f8c9"
CHANGES = "https://en.wikipedia.org/wiki/Historical_components_of_the_S%26P_500"
CURRENT = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"

#: old symbol -> (new symbol, the day it changed), for changes of symbol more
#: recent than the base file. Remove an entry once the base file has it.
RENAMES = {
    # Paramount Skydance, renamed Skydance Corporation; the day the first
    # refresh saw it, the change's own date not being known.
    "PSKY": ("SKYD", "2026-10-11"),
}

#: Stays of the base file that never were, (ticker, date_added) -> why. Reviewed
#: by hand; one the base file no longer has stops the run, to be removed here.
NOT_MEMBERS = {
    # Coca-Cola Enterprises (CIK 1491675) a second time: its own stay is CCE,
    # 1998-10-08 to 2016-05-31. CCEP is the symbol of Coca-Cola European
    # Partners plc, listed when the merger closed at the end of May 2016,
    # which was never in the index (#109).
    ("CCEP", "2016-01-04"): "Coca-Cola Enterprises, already there as CCE",
    # Times Mirror a second time, in the same daily lists under two spellings.
    ("TMC-A", "1996-01-02"): "Times Mirror, already there as TMC",
}

#: Stays the base file dates wrongly: (ticker, date_added) -> the reviewed
#: (date_added, date_removed). Same rule as NOT_MEMBERS once it is corrected.
CORRECTED = {
    # Michael Kors, renamed Capri Holdings (CIK 1530721), KORS until its symbol
    # became CPRI on 2019-01-02. The base file has CPRI from 2016-01-04, on top
    # of KORS, and ends KORS on 2018-09-19: the company twice for 32 months.
    ("KORS", "2013-11-13"): ("2013-11-13", "2019-01-02"),
    ("CPRI", "2016-01-04"): ("2019-01-02", "2020-05-12"),
}

#: Companies the base file hides. It writes a stay of before 2019 under the last
#: symbol the company had; when a member took the symbol of another member it
#: bought (Tyco that of Johnson Controls), both became one ticker and one of
#: them was lost: 487 lines in 1996 for an index of 500 (#96). Each is given the
#: symbol it had while the other company held the shared one, and the shared
#: symbol's stay is cut the day it changed hands (HANDED_OVER).
#: Dates and symbols: github.com/fja05680/sp500 at NAMES_COMMIT (MIT), files
#: "S&P 500 Ticker Intervals.csv" and inputs/sp500_changes.csv, which cite a
#: notice for most; those of Tyco, ACE and Watson were compared with the holdings
#: index funds filed with the SEC.
HIDDEN = [
    ("ALD", "1996-01-02", "1999-12-02"),  # AlliedSignal, then Honeywell International (HON)
    ("ALT", "1996-01-02", "1999-06-30"),  # Teledyne, then Allegheny Teledyne, while ATI was AirTouch
    ("CHL", "1996-01-02", "1996-04-01"),  # Chemical Banking, then Chase Manhattan
    ("CMB", "1996-04-01", "2001-01-02"),  # Chase Manhattan, then J.P. Morgan Chase (JPM)
    ("DL", "1996-01-02", "1996-08-16"),  # the old Dial Corp, renamed Viad the day it left
    ("FON", "1996-01-02", "2005-03-28"),  # Sprint, while S was Sears, Roebuck
    ("FTU", "1996-01-02", "2001-09-04"),  # First Union, then Wachovia (WB)
    ("IIN", "1996-01-02", "1998-02-23"),  # ITT Industries, while ITT was ITT Corporation
    ("MAR", "1996-01-02", "1998-05-21"),  # Marriott International, before the 1998 spin-off
    ("NB", "1996-01-02", "1998-10-01"),  # NationsBank, then Bank of America (BAC)
    ("NOB", "1996-01-02", "1998-11-03"),  # Norwest, then Wells Fargo (WFC)
    ("SBC", "1996-01-02", "2005-11-21"),  # SBC Communications, while T was AT&T Corp.
    ("SPC", "1996-01-02", "1998-10-08"),  # The St. Paul Companies, while TRV was Travelers Group
    ("CCI", "1998-10-08", "1998-11-13"),  # Citigroup, while C was Chrysler
    ("TYC", "1996-01-02", "2009-03-17"),  # Tyco International, out when it moved to Switzerland
    ("TYC", "2010-08-27", "2016-09-06"),  # back in, then Johnson Controls International (JCI)
    ("VIA-B", "1996-01-02", "2006-01-03"),  # the old Viacom, then CBS Corporation (CBS)
    ("AOL", "1999-01-04", "2001-01-12"),  # America Online, then AOL Time Warner (TWX)
    ("FSR", "1999-01-04", "2001-02-27"),  # Firstar, then U.S. Bancorp (USB)
    ("WPI", "1999-04-12", "2013-01-24"),  # Watson Pharmaceuticals, renamed Actavis
    ("ACT", "2013-01-24", "2015-06-15"),  # Actavis, then Allergan plc (AGN)
    ("ACE", "2002-01-30", "2008-07-18"),  # ACE Limited, out when it moved to Switzerland
    ("ACE", "2010-07-15", "2016-01-15"),  # back in, then Chubb Limited (CB)
    ("TAP-B", "2002-08-21", "2004-04-02"),  # Travelers Property Casualty, class B; TAP is Coors
]

#: (ticker, date_added in the base file) -> (the last day out of the company that
#: had the symbol first, the first day in of the one that took it).
HANDED_OVER = {
    ("AGN", "1996-01-02"): ("2015-03-23", "2015-06-15"),  # Allergan Inc., Allergan plc
    ("ATI", "1996-01-02"): ("1999-06-30", "1999-06-30"),  # AirTouch, Allegheny
    ("BAC", "1996-01-02"): ("1998-10-01", "1998-10-01"),  # BankAmerica, Bank of America
    ("C", "1996-01-02"): ("1998-11-13", "1998-11-13"),  # Chrysler, Citigroup
    # The old Chubb left on 2016-01-19, but ACE was already trading as CB then.
    ("CB", "1996-01-02"): ("2016-01-15", "2016-01-15"),  # The Chubb Corporation, Chubb Limited
    ("CBS", "1996-01-02"): ("2000-05-04", "2006-01-03"),  # Westinghouse then CBS, the old Viacom
    ("HON", "1996-01-02"): ("1999-12-02", "1999-12-02"),  # Honeywell Inc., Honeywell International
    ("ITT", "1996-01-02"): ("1998-02-23", "1998-02-23"),  # ITT Corporation, ITT Industries
    ("JCI", "1996-01-02"): ("2016-09-06", "2016-09-06"),  # Johnson Controls Inc., ... International
    ("JPM", "1996-01-02"): ("2001-01-02", "2001-01-02"),  # J.P. Morgan & Co., J.P. Morgan Chase
    ("MS", "1996-01-02"): ("1997-06-02", "1997-06-02"),  # Morgan Stanley Group, Dean Witter
    ("S", "1996-01-02"): ("2005-03-28", "2005-03-28"),  # Sears, Roebuck, Sprint
    ("T", "1996-01-02"): ("2005-11-21", "2005-11-21"),  # AT&T Corp., AT&T Inc.
    ("TRV", "1996-01-02"): ("1998-10-08", "1998-10-08"),  # Travelers Group, St. Paul
    ("TWX", "1996-01-02"): ("2001-01-12", "2001-01-12"),  # Time Warner, AOL Time Warner
    ("USB", "1996-01-02"): ("2001-02-26", "2001-02-27"),  # the old U.S. Bancorp, Firstar
    ("WB", "1996-01-02"): ("2001-09-04", "2001-09-04"),  # Wachovia, First Union
    ("WFC", "1996-01-02"): ("1998-11-03", "1998-11-03"),  # Wells Fargo, Norwest
}

#: The index has had 500 companies, and up to 507 lines, since 1996.
MEMBERS = range(495, 510)


def _get(url: str) -> str:
    response = requests.get(url, headers=HEADERS, timeout=60)
    response.raise_for_status()
    return response.text


def _yahoo(symbol: str) -> str:
    """A share class is written with a dash on Yahoo (BRK.B -> BRK-B)."""
    return str(symbol).strip().replace(".", "-")


def base() -> pd.DataFrame:
    frame = pd.read_csv(io.StringIO(_get(BASE)), dtype=str, keep_default_na=False)
    frame = frame.rename(columns={"start_date": "date_added", "end_date": "date_removed"})
    frame["ticker"] = frame["ticker"].map(_yahoo)
    return with_hidden(corrected(without_false_stays(frame[["ticker", "date_added", "date_removed"]])))


def without_false_stays(frame: pd.DataFrame, false_stays: Iterable[tuple] = tuple(NOT_MEMBERS)) -> pd.DataFrame:
    """The base file's stays but for those of NOT_MEMBERS."""
    keys = pd.Series(list(zip(frame["ticker"], frame["date_added"])), index=frame.index, dtype=object)
    gone = set(false_stays) - set(keys)
    if gone:
        raise RuntimeError(f"the base file no longer has {sorted(gone)}: remove it from NOT_MEMBERS")
    return frame[~keys.isin(set(false_stays))].reset_index(drop=True)


def corrected(frame: pd.DataFrame, corrections: Mapping[tuple, tuple] = CORRECTED) -> pd.DataFrame:
    """The base file's stays with the dates of CORRECTED."""
    frame = frame.copy()
    for (ticker, added), dates in corrections.items():
        row = (frame["ticker"] == ticker) & (frame["date_added"] == added)
        if not row.any() or tuple(frame.loc[row, ["date_added", "date_removed"]].iloc[0]) == dates:
            raise RuntimeError(f"the base file no longer has {ticker} as of {added}: remove it from CORRECTED")
        frame.loc[row, ["date_added", "date_removed"]] = dates
    return frame


def with_hidden(frame: pd.DataFrame, hidden: Iterable[tuple] = tuple(HIDDEN),
                handed_over: Mapping[tuple, tuple] = HANDED_OVER) -> pd.DataFrame:
    """The stays of HIDDEN added, and those of HANDED_OVER cut in two."""
    frame = frame.copy()
    second = []
    for (ticker, added), (out, in_) in handed_over.items():
        row = (frame["ticker"] == ticker) & (frame["date_added"] == added)
        removed = frame.loc[row, "date_removed"].tolist()
        if len(removed) != 1 or (removed[0] != "" and removed[0] <= in_):
            raise RuntimeError(f"the base file no longer has {ticker} from {added} past {in_}: review HANDED_OVER")
        frame.loc[row, "date_removed"] = out
        second.append((ticker, in_, removed[0]))
    more = pd.DataFrame([*second, *hidden], columns=["ticker", "date_added", "date_removed"])
    frame = pd.concat([frame, more], ignore_index=True).sort_values(["ticker", "date_added"]).reset_index(drop=True)
    after = frame.groupby("ticker")["date_added"].shift(-1)
    clash = frame[after.notna() & ((frame["date_removed"] == "") | (frame["date_removed"] > after))]
    if len(clash):
        raise RuntimeError(f"two companies under one symbol at once: {clash.values.tolist()}")
    return frame


def changes() -> pd.DataFrame:
    """Wikipedia's additions and removals: date, added, removed ('' for none)."""
    table = next(t for t in pd.read_html(io.StringIO(_get(CHANGES))) if "Effective Date" in str(t.columns[0]))
    frame = pd.DataFrame(
        {
            "date": pd.to_datetime(table.iloc[:, 0], errors="coerce").dt.date,
            "added": table.iloc[:, 1].fillna("").map(_yahoo),
            "removed": table.iloc[:, 3].fillna("").map(_yahoo),
        }
    )
    if frame["date"].isna().any():
        raise RuntimeError("a change on Wikipedia has no readable date")
    return frame.sort_values("date").reset_index(drop=True)


def current() -> set[str]:
    table = next(t for t in pd.read_html(io.StringIO(_get(CURRENT))) if "Symbol" in t.columns)
    return {_yahoo(s) for s in table["Symbol"]}


def build(history: pd.DataFrame, later: pd.DataFrame, renames: dict, today: str) -> pd.DataFrame:
    """The base history, then the changes that came after it, then the renames."""
    rows = history.to_dict("records")

    def close(ticker: str, day: str) -> None:
        stays = [r for r in rows if r["ticker"] == ticker and r["date_removed"] == ""]
        if len(stays) != 1:
            raise RuntimeError(f"{ticker} removed on {day} but it has {len(stays)} open stays")
        stays[0]["date_removed"] = day

    def open_(ticker: str, day: str) -> None:
        if any(r["ticker"] == ticker and r["date_removed"] == "" for r in rows):
            raise RuntimeError(f"{ticker} added on {day} but it is already a member")
        rows.append({"ticker": ticker, "date_added": day, "date_removed": ""})

    for change in later.itertuples(index=False):
        day = change.date.isoformat()
        if change.removed:
            close(change.removed, day)
        if change.added:
            open_(change.added, day)
    for old, (new, day) in renames.items():
        if any(r["ticker"] == old and r["date_removed"] == "" for r in rows):
            close(old, day or today)
            open_(new, day or today)
    return pd.DataFrame(rows).sort_values(["ticker", "date_added"]).reset_index(drop=True)


def members_on(history: pd.DataFrame, day: str) -> set[str]:
    """Who was in the index on `day`: added on or before it, not yet removed."""
    inside = (history["date_added"] <= day) & ((history["date_removed"] == "") | (history["date_removed"] > day))
    return set(history.loc[inside, "ticker"])


def main() -> int:
    today = date.today().isoformat()
    history = base()
    last = max(history["date_added"].max(), history["date_removed"].max())
    later = changes()
    later = later[later["date"].map(date.isoformat) > last]
    print(f"base file: {len(history)} stays up to {last}; {len(later)} later changes on Wikipedia")

    result = build(history, later, RENAMES, today)
    members, expected = members_on(result, today), current()
    if members != expected:
        print(f"the history does not end on today's index:\n  in it, not in the index: {sorted(members - expected)}"
              f"\n  in the index, not in it: {sorted(expected - members)}\n"
              "A change of symbol goes in RENAMES. Nothing written.", file=sys.stderr)
        return 1
    if len(members) not in MEMBERS:
        print(f"{len(members)} members: not the S&P 500. Nothing written.", file=sys.stderr)
        return 1

    result["as_of"] = today
    result.to_csv(OUT, index=False)
    print(f"{OUT.name}: {len(result)} stays, {result['ticker'].nunique()} tickers, {len(members)} members today")
    return 0


if __name__ == "__main__":
    sys.exit(main())
