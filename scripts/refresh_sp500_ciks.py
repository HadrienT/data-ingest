"""Regenerate the CIK of each stay of the S&P 500 membership history read by
`sp500-delistings` -- src/data_ingest/sources/data/sp500_ciks.csv.

Run by hand after refresh_sp500_membership.py, review the diff, commit it:

    SEC_USER_AGENT="Name email" python scripts/refresh_sp500_ciks.py [--cache DIR] [--keep]

A ticker is a symbol of its time and EDGAR maps today's symbols only, so the
company behind a stay that ended is found by the first of these that works,
named in `cik_source`:

  reviewed       read by hand on EDGAR, one by one (REVIEWED): a name EDGAR
                 writes otherwise or that several filers share, a symbol two
                 members had one after the other
  wikipedia      the CIK column of English Wikipedia's "List of S&P 500
                 companies" (CC BY-SA), in its last revision of each quarter
                 within the stay; the column exists since July 2014. For a
                 stay that ended, the CIK must have filed a 10-K within two
                 years before the end (the column lags some reorganisations
                 into a new holding company)
  listed         the stay's company in github.com/fja05680/sp500 (MIT), a list
                 since 1996 with the symbols and names of the time, matched to
                 a 10-K filer around the end of the stay like `name` below;
                 failing that, to a filer of any annual report from three
                 years before to a year and a half after
  edgar-ticker   EDGAR's ticker map today (company_tickers.json), if the stay
                 is open, or if that CIK filed a 10-K within two years before
                 the stay ended (a symbol reused by another company fails it)
  name           the stay's name, from the same Wikipedia revisions since 2007
                 or from the article "Historical components of the S&P 500",
                 matched to a 10-K filer of the two years before the end of
                 the stay in EDGAR's form index (same name once "Inc", "Corp"
                 etc. are dropped, else one close name and no other near it)
  full-text      EDGAR full-text search (filings since 2001) for "NYSE: T" and
                 "Nasdaq: T" in the 8-Ks of the two years before the end: the
                 company filing most of them, if it files at least three and
                 half again as many as the next, and filed a 10-K then
  unresolved     none of these

--keep reads no page of Wikipedia. It keeps the committed CIKs that came from
it, and any other that `listed` does not contradict, and looks for the rest:
the stays without one, the new ones, and those found by a symbol that another
company has today (AIT was Ameritech, and is Applied Industrial Technologies).

The script prints how often `edgar-ticker` and `name` agree with `wikipedia`
where both exist: that is the measure of their error. Full-text search is
only asked when nothing else answered, unless --compare asks it everywhere
to measure it too.

The membership writes a stay of before 2019 under the last symbol the company
had (LEHMQ), while the article and the filings have the symbol of the time
(LEH): both are searched under that one (`_sp500_symbols.symbol_on`).

Downloads: about 80 Wikipedia revisions, 124 quarterly EDGAR form indices
(~500 MB), one full-text query or two per ended stay since 2001. --cache
keeps them for the next run.
"""

from __future__ import annotations

import argparse
import difflib
import gzip
import hashlib
import io
import json
import os
import re
import sys
import time
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, Optional

import pandas as pd
import requests

from data_ingest.sources._sp500_symbols import FORMER, listed_symbol, symbol_on

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "src" / "data_ingest" / "sources" / "data"
MEMBERSHIP = DATA / "sp500_membership.csv"
OUT = DATA / "sp500_ciks.csv"

WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKI_PAGE = "List_of_S&P_500_companies"
WIKI_CHANGES = "https://en.wikipedia.org/wiki/Historical_components_of_the_S%26P_500"
WIKI_FIRST = date(2007, 4, 1)
#: The first revision with a ticker column is of 2007-03-06: read it too, for
#: the members that left before April.
WIKI_EARLIEST = date(2007, 3, 7)
EDGAR_TICKERS = "https://www.sec.gov/files/company_tickers.json"
EDGAR_FORM_INDEX = "https://www.sec.gov/Archives/edgar/full-index/{year}/QTR{quarter}/form.gz"
EDGAR_FTS = "https://efts.sec.gov/LATEST/search-index"
FTS_FIRST = date(2001, 6, 1)
ANNUAL_FORMS = ("10-K", "10-K405")
NEAR_BEFORE, NEAR_AFTER = timedelta(days=730), timedelta(days=365)
#: Foreign filers, amended and late reports: Royal Dutch files 20-Fs, Maxim
#: Integrated caught up its 10-Ks a year after it left the index.
OTHER_ANNUAL_FORMS = ("10-KT", "10-K/A", "10-K405/A", "20-F")
WIDE_BEFORE, WIDE_AFTER = timedelta(days=1100), timedelta(days=550)

#: The same history as in refresh_sp500_membership.py, at the same commit.
LISTED = ("https://raw.githubusercontent.com/fja05680/sp500/6dbde3d1160add8a45ce407d226929854229f8c9/"
          "S%26P%20500%20Ticker%20Intervals.csv")

#: (ticker, date_added) -> CIK, each read on EDGAR (the name, the former names
#: and the dates of the filings in data.sec.gov/submissions) on 2026-12-27.
REVIEWED: Dict[tuple, int] = {
    # A symbol two members had: the company of each period.
    ("AGN", "1996-01-02"): 850693,  # Allergan Inc
    ("ATI", "1996-01-02"): 904255,  # AirTouch Communications
    ("BAC", "1996-01-02"): 9672,  # BankAmerica Corp
    ("C", "1996-01-02"): 791269,  # Chrysler Corp
    ("CB", "1996-01-02"): 20171,  # Chubb Corp
    ("CBS", "1996-01-02"): 106413,  # Westinghouse Electric, then CBS Corp
    ("CCI", "1996-01-02"): 20405,  # Citicorp
    ("CMB", "1996-01-02"): 19489,  # the old Chase Manhattan Corp
    ("HON", "1996-01-02"): 48305,  # Honeywell Inc
    ("HON", "1999-12-02"): 773840,  # Honeywell International
    ("ITT", "1996-01-02"): 1001149,  # ITT Corp /NV/, bought by Starwood
    ("ITT", "1998-02-23"): 216228,  # ITT Industries
    ("JCI", "1996-01-02"): 53669,  # Johnson Controls Inc
    ("JCI", "2016-09-06"): 833444,  # Johnson Controls International, which was Tyco
    ("JPM", "1996-01-02"): 68100,  # J.P. Morgan & Co
    ("MS", "1996-01-02"): 789625,  # Morgan Stanley Group
    ("S", "1996-01-02"): 319256,  # Sears, Roebuck
    ("T", "1996-01-02"): 5907,  # AT&T Corp
    ("TRV", "1996-01-02"): 831001,  # Travelers Group, now Citigroup
    ("TWX", "1996-01-02"): 1021387,  # Time Warner Inc, now Historic TW
    ("USB", "1996-01-02"): 36104,  # First Bank System, then the old U.S. Bancorp
    ("USB", "2001-02-27"): 36104,  # Firstar's successor kept the registrant of the other
    ("VIA-B", "1996-01-02"): 813828,  # Viacom, then CBS Corporation
    ("WB", "1996-01-02"): 774203,  # the old Wachovia
    ("WFC", "1996-01-02"): 105598,  # the old Wells Fargo, now WFC Holdings
    # A name EDGAR writes otherwise, or that several filers share.
    ("AHM", "1996-01-02"): 771667,  # Ahmanson (H. F.)
    ("AN", "1996-01-02"): 93397,  # Amoco, now BP Corp North America
    ("BEV", "1996-01-02"): 812305,  # Beverly Enterprises /DE/, before the new registrant of December 1997
    ("BOAT", "1996-01-02"): 40454,  # Boatmen's Bancshares
    ("CCB", "1996-01-02"): 17109,  # Capital Cities/ABC
    ("CCTYQ", "1996-01-02"): 104599,  # Circuit City Stores
    ("CEN", "1996-01-02"): 109758,  # Ceridian, renamed Arbitron the week it left
    ("CNW", "1996-01-02"): 23675,  # Consolidated Freightways Inc, then CNF
    ("DL", "1996-01-02"): 884219,  # the old Dial, then Viad
    ("DPHIQ", "1999-05-28"): 1072342,  # Delphi Automotive Systems
    ("FTL-A", "1996-01-02"): 771298,  # Fruit of the Loom Inc
    ("GX", "1999-09-29"): 1061322,  # Global Crossing
    ("JH", "1996-01-02"): 45599,  # Harland (John H.)
    ("JHF", "2001-06-29"): 736260,  # Hancock (John) Financial Services
    ("LDW-B", "1996-01-02"): 737874,  # Laidlaw Inc
    ("LUB", "1996-01-02"): 16099,  # Luby's Cafeterias
    ("MAR", "1996-01-02"): 905036,  # the Marriott International of before the 1998 spin-off
    ("MII", "1996-01-02"): 1035972,  # Morton International, the salt and chemicals one spun off in 1997
    ("NAE", "1996-01-02"): 7314,  # NorAm Energy, before Houston Industries
    ("NGH", "1998-09-16"): 847903,  # RJR Nabisco Holdings, then Nabisco Group Holdings
    ("NRTLQ", "1996-01-02"): 72911,  # Northern Telecom, then Nortel Networks
    ("PBY", "1996-01-02"): 77449,  # Pep Boys
    ("PDG", "1996-01-02"): 819996,  # Placer Dome
    ("PWJ", "1999-06-04"): 75754,  # Paine Webber Group
    ("RYAN", "1996-01-02"): 355622,  # Ryan's Family Steakhouses
    ("SHN", "1996-01-02"): 89902,  # Shoney's
    ("UAWGQ", "1996-01-02"): 701345,  # US Airways Group
    ("UN", "1996-01-02"): 110390,  # Unilever N.V.
    ("USBC", "1996-01-02"): 101542,  # the U.S. Bancorp of Oregon
    ("USW", "1996-01-02"): 1054522,  # US West Inc, spun off from what became MediaOne in 1998
    ("WMX", "1996-01-02"): 104938,  # WMX Technologies, then the old Waste Management
}

_SUFFIX = re.compile(r"\b(inc|incorporated|corp|corporation|co|cos|company|companies|ltd|limited|plc|llc|lp|l p|the|"
                     r"de|del|new|holdings?|group|n v|nv|sa|ag|trust)\b")


class Fetcher:
    """GETs with a cache directory, a pause between requests, retries."""

    def __init__(self, cache: Optional[Path], user_agent: str):
        self.cache = cache
        self.session = requests.Session()
        self.session.headers["User-Agent"] = user_agent
        if cache:
            cache.mkdir(parents=True, exist_ok=True)

    def get(self, url: str, params: Optional[dict] = None, pause: float = 0.15, binary: bool = False):
        key = hashlib.sha1((url + json.dumps(params or {}, sort_keys=True)).encode()).hexdigest()
        path = self.cache / key if self.cache else None
        if path and path.exists():
            data = path.read_bytes()
            return data if binary else data.decode("utf-8", "replace")
        for attempt in range(1, 5):
            time.sleep(pause)
            response = self.session.get(url, params=params, timeout=120)
            if response.status_code == 404:
                return None
            if response.status_code < 400:
                if path:
                    path.write_bytes(response.content)
                return response.content if binary else response.text
            time.sleep(3 * attempt)
        raise RuntimeError(f"{url}: HTTP {response.status_code}")


def norm(name: str) -> str:
    """A company name without case, punctuation and legal suffixes."""
    s = str(name).lower().replace("&", " and ")
    s = re.sub(r"/[a-z]{2,3}/?$", "", s.strip())
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return re.sub(r"\s+", " ", _SUFFIX.sub(" ", s)).strip()


def yahoo(symbol) -> str:
    return str(symbol).strip().upper().replace(".", "-")


def wikipedia_lists(fetch: Fetcher) -> pd.DataFrame:
    """(date, symbol, name, cik) from the last revision of each quarter."""
    rows = []
    days = [WIKI_EARLIEST]
    day = WIKI_FIRST
    while day <= date.today():
        days.append(day)
        month = day.month + 3
        day = date(day.year + (month > 12), (month - 1) % 12 + 1, 1)
    for day in days:
        params = {"action": "query", "prop": "revisions", "titles": WIKI_PAGE, "rvlimit": 1, "rvdir": "older",
                  "rvstart": f"{day.isoformat()}T00:00:00Z", "rvprop": "ids", "format": "json"}
        answer = json.loads(fetch.get(WIKI_API, params, pause=1.0))
        page = next(iter(answer["query"]["pages"].values()))
        revid = page["revisions"][0]["revid"]
        html = fetch.get("https://en.wikipedia.org/w/index.php", {"oldid": revid, "action": "render"}, pause=1.0)
        for table in pd.read_html(io.StringIO(html), flavor="lxml"):
            columns = [" ".join(map(str, c)) if isinstance(c, tuple) else str(c) for c in table.columns]
            symbol = next((c for c in columns if re.search(r"symbol|ticker", c, re.I)), None)
            name = next((c for c in columns if re.search(r"security|company", c, re.I)), None)
            if symbol and name and len(table) > 300:
                table.columns = columns
                cik = next((c for c in columns if c.strip().upper() == "CIK"), None)
                for r in table.to_dict("records"):
                    rows.append((pd.Timestamp(day), yahoo(r[symbol]), str(r[name]).strip(),
                                 pd.to_numeric(r[cik], errors="coerce") if cik else None))
                break
        else:
            print(f"Wikipedia revision {revid} ({day}): no member table", file=sys.stderr)
    return pd.DataFrame(rows, columns=["date", "symbol", "name", "cik"])


def wikipedia_changes(fetch: Fetcher) -> pd.DataFrame:
    """(date, ticker, name) of the removals the changes table names."""
    html = fetch.get(WIKI_CHANGES, pause=1.0)
    table = next(t for t in pd.read_html(io.StringIO(html), flavor="lxml") if "Effective Date" in str(t.columns[0]))
    return pd.DataFrame({
        "date": pd.to_datetime(table.iloc[:, 0], errors="coerce"),
        "ticker": table.iloc[:, 3].fillna("").map(yahoo),
        "name": table.iloc[:, 4].fillna(""),
    }).query("ticker != ''")


def annual_filers(fetch: Fetcher, first_year: int) -> pd.DataFrame:
    """(cik, name, norm, filed, is_10k) of every annual report in EDGAR's
    quarterly form index; `is_10k` for a plain 10-K."""
    rows = []
    line = re.compile(r"^(\S+)\s+(.*?)\s+(\d+)\s+(\d{4}-\d{2}-\d{2})\s+\S+\s*$")
    for year in range(first_year, date.today().year + 1):
        for quarter in range(1, 5):
            if date(year, 3 * quarter - 2, 1) > date.today():
                break
            data = fetch.get(EDGAR_FORM_INDEX.format(year=year, quarter=quarter), binary=True)
            if data is None:
                continue
            for text in gzip.decompress(data).decode("latin-1").splitlines():
                if text.startswith(("10-K", "20-F")):
                    m = line.match(text)
                    if m and m.group(1) in ANNUAL_FORMS + OTHER_ANNUAL_FORMS:
                        rows.append((int(m.group(3)), m.group(2), m.group(4), m.group(1) in ANNUAL_FORMS))
    frame = pd.DataFrame(rows, columns=["cik", "name", "filed", "is_10k"])
    frame["filed"] = pd.to_datetime(frame["filed"])
    frame["norm"] = frame["name"].map(norm)
    return frame


def listed_companies(stays: pd.DataFrame, intervals: pd.DataFrame) -> Dict[tuple, str]:
    """(ticker, date_added) -> the company the list has under the symbol of the
    time on the last day of the stay."""
    out = {}
    symbols = intervals["ticker"].map(yahoo)
    for s in stays.itertuples(index=False):
        last = (date.fromisoformat(s.date_removed) if s.date_removed else date.today()) - timedelta(days=1)
        day = last.isoformat()
        hit = intervals[(symbols == listed_symbol(s.ticker, last)) & (intervals["start_date"] <= day)
                        & ((intervals["end_date"] == "") | (intervals["end_date"] > day))]
        if len(hit) == 1:
            out[s.ticker, s.date_added] = hit["company"].iloc[0]
    return out


def by_name(name: str, filers: pd.DataFrame) -> Optional[int]:
    n = norm(name)
    if not n:
        return None
    exact = filers.loc[filers["norm"] == n, "cik"].unique()
    if len(exact):
        return int(exact[0]) if len(exact) == 1 else None
    pool = filers.loc[filers["norm"].str.split().str[0] == n.split()[0], ["cik", "norm"]].drop_duplicates()
    if pool.empty:
        return None
    scores = pool.assign(score=pool["norm"].map(lambda x: difflib.SequenceMatcher(None, n, x).ratio()))
    best = scores.groupby("cik")["score"].max().sort_values(ascending=False)
    if best.iloc[0] >= 0.8 and (len(best) == 1 or best.iloc[1] < best.iloc[0] - 0.1):
        return int(best.index[0])
    return None


def by_full_text(fetch: Fetcher, ticker: str, end: pd.Timestamp) -> Optional[int]:
    start = max((end - NEAR_BEFORE).date(), date(2001, 1, 1))
    counts: Counter = Counter()
    for exchange in ("NYSE", "Nasdaq"):
        params = {"q": f'"{exchange}: {ticker}"', "dateRange": "custom", "startdt": start.isoformat(),
                  "enddt": end.date().isoformat(), "forms": "8-K"}
        answer = json.loads(fetch.get(EDGAR_FTS, params) or "{}")
        for bucket in answer.get("aggregations", {}).get("entity_filter", {}).get("buckets", []):
            m = re.search(r"\(CIK (\d+)\)", bucket["key"])
            if m:
                counts[int(m.group(1))] += bucket["doc_count"]
    top = counts.most_common(2)
    if not top or top[0][1] < 3 or (len(top) > 1 and top[0][1] < 1.5 * top[1][1]):
        return None
    return top[0][0]


def listed_as(ticker: str, wiki: pd.DataFrame) -> pd.Series:
    """The rows of the article's lists that are about `ticker`, under the
    symbol it had on each list's date. A symbol another member has taken since
    (WM, GM) is thus read for the company that had it then."""
    if ticker not in FORMER:
        return wiki["symbol"] == ticker
    then = {day: symbol_on(ticker, day.date()) for day in wiki["date"].unique()}
    return wiki["symbol"] == wiki["date"].map(then)


#: The first of these that has an answer gives the CIK.
SOURCES = ("reviewed", "wikipedia", "listed", "edgar-ticker", "name", "full-text")


def keep_committed(result: pd.DataFrame, committed: pd.DataFrame) -> pd.DataFrame:
    """`result`, with the committed CIK wherever nothing better contradicts it:
    a reviewed one always does, one of the list does when the committed one is
    not Wikipedia's."""
    old = {(r.ticker, r.date_added): (r.cik, r.cik_source) for r in committed.itertuples(index=False) if pd.notna(r.cik)}
    result = result.copy()
    for i, r in result.iterrows():
        cik, source = old.get((r["ticker"], r["date_added"]), (None, None))
        better = ("reviewed",) if source == "wikipedia" else ("reviewed", "listed")
        if cik is not None and (r["cik_source"] not in better or r["cik"] == cik):
            result.loc[i, ["cik", "cik_source"]] = [cik, source]
    return result


def resolve(stays: pd.DataFrame, wiki: pd.DataFrame, changes: pd.DataFrame, today_map: Dict[str, int],
            filers: pd.DataFrame, fetch: Optional[Fetcher], compare: bool = False,
            companies: Optional[Dict[tuple, str]] = None, reviewed: Optional[Dict[tuple, int]] = None) -> pd.DataFrame:
    """Every candidate CIK of each stay, and the one kept. `companies` is
    listed_companies()'s answer."""
    is_10k = filers["is_10k"] if "is_10k" in filers else pd.Series(True, index=filers.index)
    all_filers, filers = filers, filers[is_10k]
    today = pd.Timestamp(date.today())
    near = {}
    rows = []
    for s in stays.itertuples(index=False):
        added = pd.Timestamp(s.date_added)
        ended = s.date_removed != ""
        end = pd.Timestamp(s.date_removed) if ended else today
        last_symbol = symbol_on(s.ticker, (end - timedelta(days=1)).date())
        candidates: Dict[str, int] = {}
        seen = wiki[listed_as(s.ticker, wiki) & (wiki["date"] >= added) & (wiki["date"] <= end)].sort_values("date")
        ciks = seen["cik"].dropna()
        if len(ciks):
            candidates["wikipedia"] = int(ciks.iloc[-1])
        name = seen["name"].iloc[-1] if len(seen) else None
        if name is None and ended:
            named = changes[changes["ticker"].isin({s.ticker, last_symbol}) & ((changes["date"] - end).abs() <= timedelta(days=10))]
            name = named["name"].iloc[0] if len(named) else None

        if end not in near:
            near[end] = filers[(filers["filed"] >= end - NEAR_BEFORE) & (filers["filed"] <= end + NEAR_AFTER)]
        active = set(near[end]["cik"])
        if ended and candidates.get("wikipedia") not in active:
            # The column can lag a reorganisation: the CIK of a company
            # that no longer filed 10-Ks when the stay ended is not its own.
            candidates.pop("wikipedia", None)
        ticker_cik = today_map.get(s.ticker)
        if ticker_cik is not None and (not ended or ticker_cik in active):
            candidates["edgar-ticker"] = ticker_cik
        if name:
            found = by_name(name, near[end])
            if found is not None:
                candidates["name"] = found
        key = (s.ticker, s.date_added)
        company = (companies or {}).get(key)
        if company:
            found = by_name(company, near[end])
            if found is None:
                found = by_name(company, all_filers[(all_filers["filed"] >= end - WIDE_BEFORE)
                                                    & (all_filers["filed"] <= end + WIDE_AFTER)])
            if found is not None:
                candidates["listed"] = found
        if key in (reviewed or {}):
            candidates["reviewed"] = reviewed[key]
        if fetch is not None and ended and end.date() >= FTS_FIRST and (compare or not candidates):
            found = by_full_text(fetch, last_symbol, end)
            if found is not None and found in active:
                candidates["full-text"] = found
        source = next((k for k in SOURCES if k in candidates), "unresolved")
        rows.append({"ticker": s.ticker, "date_added": s.date_added, "cik": candidates.get(source),
                     "cik_source": source, **{f"by_{k}": v for k, v in candidates.items()}})
    return pd.DataFrame(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cache", type=Path, help="keep the downloads in this directory")
    parser.add_argument("--compare", action="store_true",
                        help="ask full-text search on every ended stay since 2001, to measure it against the others")
    parser.add_argument("--keep", action="store_true",
                        help="without Wikipedia: keep the committed CIKs that nothing contradicts, look for the others")
    args = parser.parse_args()
    agent = os.environ.get("SEC_USER_AGENT")
    if not agent:
        print("SEC_USER_AGENT must name you and give a contact address.", file=sys.stderr)
        return 1
    fetch = Fetcher(args.cache, agent)

    stays = pd.read_csv(MEMBERSHIP, dtype=str, keep_default_na=False)
    if args.keep:
        wiki = pd.DataFrame({"date": pd.to_datetime([]), "symbol": [], "name": [], "cik": []})
        changes = pd.DataFrame({"date": pd.to_datetime([]), "ticker": [], "name": []})
    else:
        wiki = wikipedia_lists(fetch)
        changes = wikipedia_changes(fetch)
    today_map = {yahoo(r["ticker"]): int(r["cik_str"]) for r in json.loads(fetch.get(EDGAR_TICKERS)).values()}
    # From 1994, the first year of EDGAR: a member that left in 1996 may have
    # filed its last 10-K in 1995.
    filers = annual_filers(fetch, 1994)
    intervals = pd.read_csv(io.StringIO(fetch.get(LISTED)), dtype=str, keep_default_na=False)
    result = resolve(stays, wiki, changes, today_map, filers, None if args.keep else fetch, args.compare,
                     listed_companies(stays, intervals), REVIEWED)
    if args.keep:
        result = keep_committed(result, pd.read_csv(OUT, dtype={"cik": "Int64"}))

    for method in ("listed", "edgar-ticker", "name", "full-text"):
        column = f"by_{method}"
        if column in result and "by_wikipedia" in result:
            both = result[result[column].notna() & result["by_wikipedia"].notna()]
            print(f"{method}: agrees with wikipedia on {(both[column] == both['by_wikipedia']).sum()} of {len(both)}")
    ended = result[stays["date_removed"] != ""]
    print(f"{len(result)} stays, {len(ended)} ended; cik_source of the ended ones: "
          f"{ended['cik_source'].value_counts().to_dict()}")

    out = result[["ticker", "date_added", "cik", "cik_source"]].copy()
    out["cik"] = out["cik"].astype("Int64")
    out.sort_values(["ticker", "date_added"]).to_csv(OUT, index=False)
    print(f"{OUT.name}: written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
