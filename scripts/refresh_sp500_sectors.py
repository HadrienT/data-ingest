"""Regenerate the sectors of the S&P 500's members read by `sp500-sectors`, two
files of which one is published:

  sic    src/data_ingest/sources/data/sp500_sic_sectors.csv, to review and commit
  gics   $REFERENCE_DIR/sp500_gics_sectors.csv (data/reference by default), never
         to be committed: see src/data_ingest/sources/sp500_sectors.py

Run by hand after refresh_sp500_membership.py and refresh_sp500_ciks.py:

    SEC_USER_AGENT="Name email" python scripts/refresh_sp500_sectors.py [--cache DIR] [--full] [--sic-only]

Sources, both free:
  gics   English Wikipedia (CC BY-SA 4.0), the history of "List of S&P 500
         companies": the last revision of each day since 2007-03-06 that was
         not reverted
  sic    SEC EDGAR (public domain): the SIC code in the header of every 10-K
         of the members' CIKs (data/sp500_ciks.csv), mapped to the Fama-French
         12 and 49 industries with the definitions of Kenneth French's data
         library. Those are downloaded and not committed: the library forbids
         redistribution

What the table means, and what can be wrong in it, is in
src/data_ingest/sources/sp500_sectors.py.

Downloads: about 70 requests of 25 revisions to Wikipedia, seven seconds
apart (its API answers 429 to a faster reader), and from EDGAR one listing per
company plus one header per new 10-K. Without --full the SIC codes of the
committed file are kept and only the 10-Ks filed since it was made are read; a
--sic-only leaves Wikipedia and the gics file alone. A
full run reads about 15,000 headers, an hour and a half at three a second.
Do not run it at the same time as the SEC sources (Saturday 04:30 and 05:00
UTC, Sunday 06:00): they share the address the SEC counts requests by, and it
answers 429 to all of them once one goes too fast.
"""

from __future__ import annotations

import argparse
import gzip
import html
import io
import json
import re
import sys
import time
import zipfile
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

import pandas as pd
import requests

from data_ingest.sources import _sec_common, sp500_delistings, sp500_membership, sp500_sectors
from data_ingest.sources._sp500_symbols import symbol_on
from data_ingest.sources._sec_common import SUBMISSION_TEXT_URL, SUBMISSIONS_PAGE_URL, SUBMISSIONS_URL, SecClient
from data_ingest.sources.sp500_sectors import GICS_FILE, GICS_SECTORS, SIC_FILE, UNKNOWN

#: Seconds between two requests to EDGAR, slower than the sources: this reads
#: for an hour and a half (8,138 headers in a row without a 429, 2026-12-19).
EDGAR_PAUSE_S = 0.34
WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKI_PAGE = "List of S&P 500 companies"
#: Says what it is and no more: neither this project nor its owner.
WIKI_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; index-history/1.0)"}
WIKI_PAUSE_S = 7
WIKI_BATCH = 25
FF_URL = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/Siccodes{n}.zip"

#: The first revision with a sub-industry, and the first with a sector.
FIRST_REVISION = date(2007, 3, 6)
FIRST_SECTOR = date(2008, 1, 18)
#: Fewer tickers than this is a broken revision (a blanked or cut table).
MIN_TICKERS = 450

#: A stock listed within this many days of entering the index had its sector
#: from the first day: 96 % of the 439 entries since 2008-01-18 are, and 63 %
#: within two days (measured on the article's history, 2026-12-19).
ENTRY_LAG = timedelta(days=92)
#: A sector that gave way to the previous one within a year was a mistake: GE
#: in Energy for three months, Windstream in Utilities for four.
REVERTED = timedelta(days=366)
#: One replaced by a third within two weeks too (Weyerhaeuser in Materials
#: for twelve days, between Financials and Real Estate).
FLEETING = timedelta(days=14)

Pair = Tuple[str, str]
IT, CD, CS, TEL, FIN = ("Information Technology", "Consumer Discretionary", "Communication Services",
                        "Telecommunication Services", "Financials")
#: The day the index applied each revision of the GICS structure, and the
#: moves it made. The article followed by up to 44 days (2016).
REVISIONS: Dict[date, set] = {
    date(2016, 9, 19): {(FIN, "Real Estate")},
    date(2018, 9, 24): {(TEL, CS), (CD, CS), (IT, CS), (IT, CD)},
    date(2023, 3, 20): {(IT, FIN), (IT, "Industrials"), (CD, "Consumer Staples")},
}
REVISION_EARLY, REVISION_LATE = timedelta(days=7), timedelta(days=60)

#: The article's other names for a sector.
SECTOR_NAMES = {"Telecommunications Services": TEL, "Basic Materials": "Materials"}
#: A sub-industry of 2007 that no member of January 2008 had.
SUB_INDUSTRIES = {"Health Care Supplies": "Health Care"}

#: One share class, spelled several ways over the years.
SPELLINGS = {"BFB": "BF-B", "BRKB": "BRK-B", "VIA-B": "VIAB"}

ANNUAL_FORMS = ("10-K", "10-K405", "10-KT", "20-F")
#: How far before a stay its last 10-K may have been filed: a year, and the
#: time a late filer takes.
ANNUAL_BEFORE = timedelta(days=550)
HEADER_BYTES = 6000


class Seen(NamedTuple):
    """What one revision of the article, or one filing, says of a stock."""

    day: date
    value: str
    source: str


# ─────────────────────────────────────────────────────────────── Wikipedia ───


def _cell(text: str) -> str:
    """A cell of a wikitable as it is shown: references, markup and links out."""
    text = re.sub(r"<ref[^>]*/>|<ref.*?</ref>|<!--.*?-->|<sup.*?</sup>", "", text, flags=re.S)
    text = re.sub(r"\{\{[^{}|]*\|\s*(?:1=)?([^{}|]*)(?:\|[^{}]*)?\}\}", r"\1", text)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text)
    text = re.sub(r"\[https?://\S+\s+([^\]]*)\]", r"\1", text)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>|'''?", "", text))).strip()


def table_rows(wikitext: str) -> List[List[str]]:
    """The rows of the article's first table, its members."""
    start = wikitext.find("{|")
    end = wikitext.find("\n|}", start)
    table = re.sub(r"<!--.*?-->", "", wikitext[start:end if end > 0 else None], flags=re.S)
    rows = []
    for part in re.split(r"\n\|-[^\n]*", table):
        cells: List[str] = []
        for line in part.split("\n"):
            if line.startswith("|") and not line.startswith(("|+", "|}")):
                cells += [_cell(c) for c in line.lstrip("|").split("||")]
        if len(cells) >= 4:
            rows.append(cells)
    return rows


_TICKER = re.compile(r"[A-Z][A-Z0-9]{0,4}(?:-[A-Z]{1,2})?")


def members_in(wikitext: str) -> Dict[str, Tuple[Optional[str], Optional[str]]]:
    """{symbol: (sector, sub-industry)} of one revision. The sector column is
    found by its values: the columns moved, and were swapped for months."""
    out: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
    for cells in table_rows(wikitext):
        at = next((i for i, c in enumerate(cells) if SECTOR_NAMES.get(c, c) in GICS_SECTORS), None)
        if at is not None:
            symbols, value = cells[:2], (SECTOR_NAMES.get(cells[at], cells[at]), None)
        else:  # 2007: company, symbol, filings, sub-industry
            symbols, value = cells[1::-1], (None, cells[3])
        for symbol in (s.upper().replace(".", "-") if s.isupper() else "" for s in symbols):
            if _TICKER.fullmatch(symbol):
                out[SPELLINGS.get(symbol, symbol)] = value
                break
    return out


def sub_industry_sectors(revisions: Sequence[Tuple[date, str, dict]]) -> Dict[str, str]:
    """The sector of each 2007 sub-industry: the one its members have in the
    first revision that gives sectors. Two would be a mistake in the reading."""
    last: Dict[str, str] = {}
    for day, _, members in revisions:
        if day >= FIRST_SECTOR:
            break
        last.update({symbol: sub for symbol, (_, sub) in members.items() if sub})
    found: Dict[str, set] = defaultdict(set)
    first = next(members for day, _, members in revisions if day >= FIRST_SECTOR)
    for symbol, sub in last.items():
        if symbol in first and first[symbol][0]:
            found[sub].add(first[symbol][0])
    several = {sub: sectors for sub, sectors in found.items() if len(sectors) > 1}
    if several:
        raise RuntimeError(f"sub-industries in two sectors: {several}")
    return {**SUB_INDUSTRIES, **{sub: next(iter(sectors)) for sub, sectors in found.items()}}


def without_mistakes(seen: Sequence[Seen]) -> List[Seen]:
    """The first sighting of each sector, less those that did not last."""
    runs: List[Seen] = []
    for s in seen:
        if not runs or runs[-1].value != s.value:
            runs.append(s)
    changed = True
    while changed:
        changed = False
        for i in range(1, len(runs) - 1):
            lasted = runs[i + 1].day - runs[i].day
            reverted = runs[i + 1].value == runs[i - 1].value
            if lasted <= (REVERTED if reverted else FLEETING):
                del runs[i:i + 2 if reverted else i + 1]
                changed = True
                break
    return runs


def gics_spells(start: date, end: Optional[date], seen: Sequence[Seen]) -> List[dict]:
    """The sectors of one stay [start, end), from what the article showed
    during it."""
    rows: List[dict] = []
    previous = None
    for s in without_mistakes(seen):
        day, evidence = s.day, "first-seen"
        if previous is None:
            if day - start <= ENTRY_LAG:
                day, evidence = start, "entry"
            else:
                rows.append(_row(start, UNKNOWN))
        else:
            for applied, moves in REVISIONS.items():
                if (previous, s.value) in moves and applied - REVISION_EARLY <= day <= applied + REVISION_LATE:
                    day, evidence = max(applied, start), "gics-revision"
        if end is not None and day >= end:
            break  # the article applied it before the index did, and the stock left in between
        rows.append(_row(day, evidence, sector=s.value, source=s.source))
        previous = s.value
    return _close(rows or [_row(start, UNKNOWN)], end)


def _row(day: date, evidence: str, **values) -> dict:
    return {"valid_from": day, "evidence": evidence, "sector": None, "industry": None, "sic": None, "source": None,
            **values}


def _close(rows: List[dict], end: Optional[date]) -> List[dict]:
    """Each spell ends where the next starts; an empty one goes."""
    ends = [r["valid_from"] for r in rows[1:]] + [end]
    return [{**r, "valid_to": e} for r, e in zip(rows, ends) if e is None or r["valid_from"] < e]


class Wikipedia:
    """The article's history, cached by batch of revisions."""

    def __init__(self, cache: Optional[Path]):
        self.cache = cache
        self.session = requests.Session()
        self.session.headers.update(WIKI_HEADERS)

    def _get(self, **params) -> dict:
        params = {"action": "query", "prop": "revisions", "format": "json", "formatversion": 2, "maxlag": 5, **params}
        for _ in range(20):
            time.sleep(WIKI_PAUSE_S)
            response = self.session.get(WIKI_API, params=params, timeout=120)
            if response.status_code == 200 and "error" not in response.json():
                return response.json()
            time.sleep(max(60, int(response.headers.get("Retry-After") or 0)))
        raise RuntimeError(f"Wikipedia: HTTP {response.status_code}, {response.text[:200]}")

    def revisions(self) -> List[Tuple[date, str, dict]]:
        """(day, revision, its members), the last sound one of each day."""
        last: Dict[str, int] = {}
        more: dict = {}
        while True:
            answer = self._get(titles=WIKI_PAGE, rvlimit="max", rvdir="newer", rvprop="ids|timestamp|tags",
                               rvstart=f"{FIRST_REVISION}T00:00:00Z", **more)
            for r in answer["query"]["pages"][0]["revisions"]:
                if "mw-reverted" not in r["tags"]:
                    last[r["timestamp"][:10]] = r["revid"]
            if "continue" not in answer:
                break
            more = answer["continue"]
        texts = self._texts(list(last.values()))
        out = []
        for day, revid in sorted(last.items()):
            members = members_in(texts.get(revid) or "")
            if len(members) < MIN_TICKERS:
                print(f"revision {revid} ({day}): {len(members)} members, skipped", file=sys.stderr)
            else:
                out.append((date.fromisoformat(day), str(revid), members))
        return out

    def _texts(self, revids: Sequence[int]) -> Dict[int, str]:
        texts: Dict[int, str] = {}
        if self.cache:
            for path in self.cache.glob("wiki-*.json.gz"):
                texts.update({int(k): v for k, v in json.loads(gzip.decompress(path.read_bytes())).items()})
        missing = [r for r in revids if r not in texts]
        while missing:
            # An answer stops at a size limit: what it leaves out is asked again.
            answer = self._get(revids="|".join(map(str, missing[:WIKI_BATCH])), rvprop="ids|content", rvslots="main")
            got = {r["revid"]: r["slots"]["main"].get("content") or ""
                   for page in answer["query"]["pages"] for r in page.get("revisions", [])}
            if not got:
                raise RuntimeError(f"Wikipedia has no revision {missing[:WIKI_BATCH]}")
            if self.cache:
                (self.cache / f"wiki-{missing[0]}.json.gz").write_bytes(gzip.compress(json.dumps(got).encode()))
            texts.update(got)
            missing = [r for r in missing if r not in got]
            print(f"Wikipedia: {len(missing)} revisions to go", file=sys.stderr)
        return texts


# ─────────────────────────────────────────────────────────────────── EDGAR ───


def header_sic(header: str, cik: int) -> Optional[str]:
    """The SIC code a filing's header gives to one of its filers (a parent
    and its subsidiaries can file together)."""
    for block in re.split(r"\n\s*(?:FILER|FILED BY|SUBJECT COMPANY):", header)[1:]:
        key = re.search(r"CENTRAL INDEX KEY:\s*(\d+)", block)
        if key and int(key.group(1)) == cik:
            code = re.search(r"STANDARD INDUSTRIAL CLASSIFICATION:[^\n]*?\[?(\d{4})\]?[ \t]*(?:\n|$)", block)
            return code.group(1) if code and code.group(1) != "0000" else None
    return None


def annual_reports(client: SecClient, cik: int, since: date, until: date) -> List[Tuple[date, str]]:
    """(filed, accession) of a company's annual reports in [since, until]."""
    payload = client.get_json(SUBMISSIONS_URL.format(cik=cik))
    if payload is None:
        return []
    pages = [payload["filings"]["recent"]]
    for extra in payload["filings"].get("files", []):
        if extra["filingFrom"] <= until.isoformat() and extra["filingTo"] >= since.isoformat():
            pages.append(client.get_json(SUBMISSIONS_PAGE_URL.format(name=extra["name"])) or {})
    return sorted(
        (date.fromisoformat(page["filingDate"][i]), page["accessionNumber"][i])
        for page in pages
        for i, form in enumerate(page.get("form", []))
        if form in ANNUAL_FORMS and since.isoformat() <= page["filingDate"][i] <= until.isoformat()
    )


def parse_industries(text: str) -> List[Tuple[str, int, int]]:
    """(industry, first code, last code) of a Siccodes file."""
    ranges, name = [], None
    for line in text.splitlines():
        head = re.match(r"\s{0,2}\d+\s+(\S+)", line)
        codes = re.match(r"\s+(\d{4})-(\d{4})", line)
        if codes and name:
            ranges.append((name, int(codes.group(1)), int(codes.group(2))))
        elif head:
            name = head.group(1)
    return ranges


def industry_of(sic: str, ranges: Sequence[Tuple[str, int, int]]) -> str:
    """A code in no range is `Other`, the last industry of both lists."""
    return next((name for name, lo, hi in ranges if lo <= int(sic) <= hi), "Other")


def sic_spells(start: date, end: Optional[date], seen: Sequence[Seen], ff12, ff49) -> List[dict]:
    """The industries of one stay, from the codes of the 10-Ks filed before
    and during it."""
    rows: List[dict] = []
    before = [s for s in seen if s.day <= start]
    if not before:
        rows.append(_row(start, UNKNOWN))
    for s in before[-1:] + [s for s in seen if s.day > start]:
        if end is not None and s.day >= end:
            break
        if rows and rows[-1]["sic"] == s.value:
            continue
        rows.append(_row(max(s.day, start), "filing", sector=industry_of(s.value, ff12),
                         industry=industry_of(s.value, ff49), sic=s.value, source=s.source))
    return _close(rows, end)


def read_sics(client: SecClient, spans: Dict[int, List[Tuple[date, date]]], known: Dict[int, List[Seen]],
              since: Optional[date]) -> Dict[int, List[Seen]]:
    """The codes of each CIK over its stays. With `since`, those of `known`
    are kept and only the 10-Ks filed from that day on are read."""
    out: Dict[int, List[Seen]] = {}
    for n, (cik, stays) in enumerate(sorted(spans.items())):
        seen = list(known.get(cik, ()))
        new = since is None or cik not in known
        wanted = [(lo if new else max(lo, since), hi) for lo, hi in stays]
        wanted = [(lo, hi) for lo, hi in wanted if lo <= hi]
        if wanted:
            for filed, accession in annual_reports(client, cik, min(w[0] for w in wanted), max(w[1] for w in wanted)):
                if any(lo <= filed <= hi for lo, hi in wanted):
                    header = client.get_text(SUBMISSION_TEXT_URL.format(cik=cik, accession=accession), HEADER_BYTES)
                    sic = header_sic(header or "", cik)
                    if sic:
                        seen.append(Seen(filed, sic, accession))
        out[cik] = sorted(set(seen))
        if n % 100 == 0:
            print(f"EDGAR: {n} of {len(spans)} companies", file=sys.stderr)
    return out


def known_sics(old: pd.DataFrame, stays: pd.DataFrame, ciks: Dict[tuple, int]) -> Dict[int, List[Seen]]:
    """The codes the committed file holds, by CIK. A company with a stay the
    file does not have is left out, to be read whole: it may have filed
    while it was out of the index."""
    rows = old[old["scheme"] == "sic"].sort_values("valid_from")
    of_ticker = {ticker: list(group.itertuples(index=False)) for ticker, group in rows.groupby("ticker")}
    known: Dict[int, List[Seen]] = defaultdict(list)
    incomplete = set()
    for stay in stays.itertuples(index=False):
        cik = ciks.get((stay.ticker, stay.date_added))
        mine = [r for r in of_ticker.get(stay.ticker, ())
                if stay.date_added <= r.valid_from and (stay.date_removed is None or r.valid_from < stay.date_removed)]
        if not mine or mine[0].valid_from != stay.date_added:
            incomplete.add(cik)
        known[cik].extend(Seen(r.valid_from, r.sic, r.source) for r in mine if r.evidence != UNKNOWN)
    return {cik: sorted(seen) for cik, seen in known.items() if cik is not None and seen and cik not in incomplete}


def french_industries(n: int) -> List[Tuple[str, int, int]]:
    response = requests.get(FF_URL.format(n=n), headers=WIKI_HEADERS, timeout=120)
    response.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        return parse_industries(archive.read(archive.namelist()[0]).decode("latin-1"))


# ──────────────────────────────────────────────────────────────────── build ───


def build(stays: pd.DataFrame, ciks: Dict[tuple, int], revisions, sics: Dict[int, List[Seen]], ff12, ff49,
          as_of: date) -> pd.DataFrame:
    """Both schemes over every stay, or `sic` alone when `revisions` is None."""
    sub_sector = sub_industry_sectors(revisions) if revisions is not None else {}
    rows = []
    for stay in stays.itertuples(index=False):
        start, end = stay.date_added, stay.date_removed
        seen = []
        for day, revid, members in revisions or ():
            if day < start or (end is not None and day >= end):
                continue
            sector, sub = members.get(symbol_on(stay.ticker, day), (None, None))
            sector = sector or sub_sector.get(sub)
            if sector:
                seen.append(Seen(day, sector, revid))
        cik = ciks.get((stay.ticker, stay.date_added))
        for scheme, spells in (("gics", gics_spells(start, end, seen)),
                               ("sic", sic_spells(start, end, sics.get(cik, []), ff12, ff49))):
            if scheme == "gics" and revisions is None:
                continue
            rows += [{"scheme": scheme, "ticker": stay.ticker, **spell} for spell in spells]
    frame = pd.DataFrame(rows).sort_values(["scheme", "ticker", "valid_from"]).reset_index(drop=True)
    frame = frame.astype(object).where(frame.notna(), None)
    frame["as_of"] = as_of
    return frame[sp500_sectors.SP500Sectors.table.column_names]


def coverage(frame: pd.DataFrame, stays: pd.DataFrame, years: Iterable[int]) -> pd.DataFrame:
    """The share of the members whose sector is known, on the first day of
    each year."""
    rows = []
    for year in years:
        day = max(date(year, 1, 2), date(1996, 1, 2))
        members = sp500_membership.members_on(stays, day)
        row = {"year": year, "members": len(members)}
        for scheme in sorted(set(frame["scheme"])):
            sectors = sp500_sectors.sectors_on(frame, scheme, day)
            if set(sectors) != members:
                raise RuntimeError(f"{scheme} on {day}: rows for {sorted(set(sectors) ^ members)[:5]} and no stay, or the reverse")
            row[scheme] = round(100 * sum(s is not None for s in sectors.values()) / len(members), 1)
        rows.append(row)
    return pd.DataFrame(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cache", type=Path, help="keep Wikipedia's revisions in this directory")
    parser.add_argument("--full", action="store_true", help="read the SIC code of every 10-K again")
    parser.add_argument("--sic-only", action="store_true", help="leave the gics file as it is, and Wikipedia unread")
    args = parser.parse_args()
    if args.cache:
        args.cache.mkdir(parents=True, exist_ok=True)

    _sec_common.MIN_INTERVAL = EDGAR_PAUSE_S
    today = date.today()
    stays = sp500_membership.load()
    ciks = {(r.ticker, r.date_added): int(r.cik) for r in sp500_delistings.load_ciks().itertuples() if pd.notna(r.cik)}
    spans: Dict[int, List[Tuple[date, date]]] = defaultdict(list)
    for stay in stays.itertuples(index=False):
        if (stay.ticker, stay.date_added) in ciks:
            spans[ciks[stay.ticker, stay.date_added]].append(
                (stay.date_added - ANNUAL_BEFORE, stay.date_removed or today))

    known: Dict[int, List[Seen]] = {}
    since = None
    if SIC_FILE.exists() and not args.full:
        old = sp500_sectors.read(SIC_FILE)
        since = old["as_of"].max()
        known = known_sics(old, stays, ciks)

    frame = build(stays, ciks, None if args.sic_only else Wikipedia(args.cache).revisions(),
                  read_sics(SecClient(), spans, known, since),
                  french_industries(12), french_industries(49), today)
    print(coverage(frame, stays, range(1996, today.year + 1)).to_string(index=False))
    print(Counter(zip(frame["scheme"], frame["evidence"])))
    GICS_FILE.parent.mkdir(parents=True, exist_ok=True)
    for scheme, path in (("gics", GICS_FILE), ("sic", SIC_FILE)):
        if scheme == "gics" and args.sic_only:
            continue
        part = frame[frame["scheme"] == scheme]
        part.to_csv(path, index=False)
        print(f"{path}: {len(part)} spells")
    return 0


if __name__ == "__main__":
    sys.exit(main())
