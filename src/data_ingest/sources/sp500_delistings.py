"""When an S&P 500 member that left the index stopped trading, and why.

A backtest holding a stock on the day it vanishes needs to know that it
vanished, and how: taken over for cash or shares, struck off by its exchange,
or simply dropped from the index and still trading. One row per stay of
`prices.sp500_membership` that has ended (`date_removed` set), keyed like it
on (`ticker`, `date_added`), and saying what became of the company.

**Origin.** SEC EDGAR, free, no key (the User-Agent and rate rules are in
`_sec_common`):

- **Form 25 / 25-NSE**, the notice that a class of securities is removed from
  listing on an exchange (17 CFR 240.12d2-2). The exchange files a 25-NSE,
  the issuer a 25. Electronic since 2005-2006; earlier Form 25s exist only in
  part. The XML of a 25-NSE gives the exchange, the class of security and
  the rule provision, which is the reason:

  | rule             | `reason`       | what it means                                                   |
  |------------------|----------------|-----------------------------------------------------------------|
  | 12d2-2(a)(1)/(2) | `redeemed`     | the whole class called, redeemed or paid at maturity            |
  | 12d2-2(a)(3)     | `substituted`  | the shares now stand for other securities or cash: a merger      |
  | 12d2-2(a)(4)     | `extinguished` | every right of the class extinguished (cash merger, bankruptcy) |
  | 12d2-2(b)        | `exchange`     | struck off by the exchange: listing standards, bankruptcy       |
  | 12d2-2(c)        | `issuer`       | withdrawn by the issuer: going private, or a move to another exchange |

- **Form 15** (15-12B, 15-12G, 15-15D), the end of the registration: before
  2005 a company that left its exchange filed one, after a merger usually a
  few days after the last trade. Used when no Form 25 is found.
- The submissions JSON of each company, which lists its filings.

**Which company is the ticker.** A ticker is a symbol of its time, reused
over the years, and EDGAR's ticker map knows today's symbols only. The CIK
of each stay is read from `data/sp500_ciks.csv`, committed and regenerated
by `scripts/refresh_sp500_ciks.py`, which says how each was found
(`cik_source`); a stay that file does not cover (one that ended after its
last refresh) falls back to EDGAR's ticker map of the day
(`edgar-ticker-now`).

**Method.** For each ended stay, the filings of its CIK from 30 days before
`date_removed` to 365 days after it, in this order:

| `status`        | when                                                                     |
|-----------------|--------------------------------------------------------------------------|
| `symbol_change` | the same CIK starts another stay the day this one ends (FB -> META)      |
| `delisted`      | a Form 25 / 25-NSE on its common stock (or a class it does not name)     |
| `deregistered`  | no Form 25, a Form 15: the registration ended                            |
| `still_trading` | none of those, and the company filed a 10-K or 10-Q more than 90 days after it left, or has a ticker in EDGAR's map today |
| `not_found`     | the CIK is known, none of the above                                      |
| `no_cik`        | the company could not be identified                                      |

`filed` is the filing's date. For a merger (`substituted`, `extinguished`)
the exchange files on the closing day or the next one, and the last trade is
on that day or the day before; the removal takes effect ten days after the
filing. For `exchange` the stock was usually suspended before, and may go on
trading over the counter. A routine run looks at the stays that ended in
the last two years; `--full` at all of them.

**What is not here: the delisting return.** CRSP's delisting return (the
value a holder got for the share once it stopped trading: the cash of a
takeover, the last OTC quote of a bankrupt company) has no free source.
The backtest applies a declared rule instead, such as Shumway's (1997):
about -30 % for a delisting for performance (`exchange` here), the last
price or the deal's terms otherwise.

**What can be wrong.**

- Coverage is uneven in time: Form 25 is on EDGAR from 2005-2006, Form 15
  from 1996, and the CIKs of stays that ended before 2007 are mostly
  unknown (no free list maps their tickers). See docs/sources.md for the
  shares measured.
- A CIK found by name or by full-text search (`cik_source`) can be the wrong
  company; the refresh script checks each against the others where it can.
- A Form 25 within the window may concern a later event (a company dropped
  for its size that went bankrupt ten months later): `filed` minus
  `date_removed` says how far apart they are.
- `delisted` with `issuer` can be a move to another exchange, not a stop.
- A company that reorganised into a new holding company changes CIK: the
  stay's CIK is the one of its last years, the old entity's Form 25 is not
  read. Conversely the reorganisation itself is a Form 25 (`substituted`)
  although the shares went on trading under the new holding: when it falls
  within a year of the exit it is read as the delisting.
- A bank without a holding company files with its bank regulator, not the
  SEC (Signature Bank, First Republic): its failure has no Form 25 here and
  comes out `no_cik` (it never filed a 10-K with the SEC).
- A pre-2005 Form 25, or one filed by the issuer, has no XML: `rule`,
  `reason`, `exchange` and `security` are empty.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from typing import Dict, Iterable, List, Optional, Set

import pandas as pd

from ..config import DATA_DIR
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode
from . import sp500_membership
from ._sec_common import ARCHIVE_URL, SUBMISSIONS_PAGE_URL, SUBMISSIONS_URL, SecClient, normalize_ticker

logger = logging.getLogger("data_ingest.sp500_delistings")

CIKS_FILE = DATA_DIR / "sp500_ciks.csv"

DELISTING_FORMS = ("25-NSE", "25")
DEREGISTRATION_FORMS = ("15-12B", "15-12G", "15-15D")
REPORT_FORMS = ("10-K", "10-Q", "10-K405", "20-F", "40-F")
BEFORE = timedelta(days=30)
AFTER = timedelta(days=365)
#: A company still filing its reports this long after it left the index
#: had not stopped trading when it left.
STILL_REPORTING = timedelta(days=90)

REASONS = {"a1": "redeemed", "a2": "redeemed", "a3": "substituted", "a4": "extinguished", "b": "exchange", "c": "issuer"}
_RULE = re.compile(r"12d2-2\s*\(([abc])\)(?:\s*\((\d)\))?")
_COMMON = re.compile(r"common|ordinary", re.I)
_NOT_COMMON = re.compile(r"preferred|note|debenture|bond|warrant|right|unit|%|\bdue\b|trust\b|linked|matur", re.I)
_SHARES = re.compile(r"share|stock", re.I)


def load_ciks() -> pd.DataFrame:
    """(ticker, date_added) -> cik, cik_source, from the committed file."""
    frame = pd.read_csv(CIKS_FILE, dtype={"ticker": str, "date_added": str, "cik": "Int64", "cik_source": str})
    frame["date_added"] = pd.to_datetime(frame["date_added"]).dt.date
    return frame


def parse_form25(xml: str) -> Dict[str, Optional[str]]:
    """The exchange, class of security and rule of a 25-NSE's primary_doc.xml."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return {"exchange": None, "security": None, "rule": None, "reason": None}

    def text(path: str) -> Optional[str]:
        node = root.find(path)
        return node.text.strip() if node is not None and node.text and node.text.strip() else None

    provision = text("ruleProvision") or ""
    match = _RULE.search(provision)
    rule = reason = None
    if match:
        part, number = match.group(1), match.group(2) or ""
        rule = f"12d2-2({part})" + (f"({number})" if number else "")
        reason = REASONS.get(part + number) or REASONS.get(part)
    return {
        "exchange": text("exchange/entityName"),
        "security": text("descriptionClassSecurity"),
        "rule": rule,
        "reason": reason,
    }


def is_common(security: Optional[str]) -> bool:
    """Whether a Form 25's class is the common stock: it names it ("Common
    stock and preferred stock" does), or names shares and nothing else. An
    unnamed class counts."""
    if not security or _COMMON.search(security):
        return True
    return bool(_SHARES.search(security)) and not _NOT_COMMON.search(security)


def last_report(pages: Iterable[dict]) -> Optional[date]:
    """The date of the latest 10-K or 10-Q in a company's submissions pages."""
    dates = [
        date.fromisoformat(page["filingDate"][i])
        for page in pages
        for i, form in enumerate(page.get("form", []))
        if form in REPORT_FORMS
    ]
    return max(dates) if dates else None


def filings_of(pages: Iterable[dict], cik: int) -> List[dict]:
    """The Form 25 and Form 15 filings in a company's submissions pages."""
    wanted = set(DELISTING_FORMS) | set(DEREGISTRATION_FORMS)
    rows = []
    for page in pages:
        for i, form in enumerate(page.get("form", [])):
            if form not in wanted:
                continue
            accession = page["accessionNumber"][i]
            document = page.get("primaryDocument", [""] * (i + 1))[i] or ""
            rows.append({
                "cik": cik,
                "form": form,
                "filed": date.fromisoformat(page["filingDate"][i]),
                "accession": accession,
                # A 25-NSE's primary document is shown through a stylesheet
                # (xslF25X02/primary_doc.xml); the raw XML is one level up.
                "document": document.split("/")[-1],
            })
    return sorted(rows, key=lambda r: (r["filed"], r["accession"]))


def document_url(filing: dict) -> Optional[str]:
    if not filing.get("document"):
        return None
    return ARCHIVE_URL.format(cik=filing["cik"], accession=filing["accession"].replace("-", ""), document=filing["document"])


def classify(
    stay: dict,
    cik: Optional[int],
    filings: List[dict],
    form25: Dict[str, Dict[str, Optional[str]]],
    symbol_changed: bool,
    has_ticker_today: bool,
    reported: Optional[date] = None,
) -> dict:
    """The row of one ended stay. `filings` are its CIK's Form 25 and 15
    filings, `form25` the parsed 25-NSE documents by accession, `reported`
    the date of its latest 10-K or 10-Q."""
    row = {
        "ticker": stay["ticker"], "date_added": stay["date_added"], "date_removed": stay["date_removed"],
        "cik": cik, "cik_source": stay.get("cik_source"), "status": None, "form": None, "accession": None,
        "filed": None, "exchange": None, "security": None, "rule": None, "reason": None, "url": None,
    }
    if cik is None:
        row["status"] = "no_cik"
        return row
    if symbol_changed:
        row["status"] = "symbol_change"
        return row
    lo, hi = stay["date_removed"] - BEFORE, stay["date_removed"] + AFTER
    inside = [f for f in filings if lo <= f["filed"] <= hi]
    for f in inside:
        if f["form"] not in DELISTING_FORMS:
            continue
        details = form25.get(f["accession"], {})
        if not is_common(details.get("security")):
            continue
        row.update(status="delisted", form=f["form"], accession=f["accession"], filed=f["filed"], url=document_url(f),
                   **{k: details.get(k) for k in ("exchange", "security", "rule", "reason")})
        return row
    for f in inside:
        if f["form"] in DEREGISTRATION_FORMS:
            row.update(status="deregistered", form=f["form"], accession=f["accession"], filed=f["filed"], url=document_url(f))
            return row
    still = has_ticker_today or (reported is not None and reported > stay["date_removed"] + STILL_REPORTING)
    row["status"] = "still_trading" if still else "not_found"
    return row


def symbol_changes(stays: pd.DataFrame) -> Set[tuple]:
    """(ticker, date_added) of the ended stays whose CIK opens another stay
    the day they end."""
    opened = {(r.cik, r.date_added) for r in stays.itertuples() if pd.notna(r.cik)}
    return {
        (r.ticker, r.date_added)
        for r in stays.itertuples()
        if r.date_removed is not None and pd.notna(r.cik) and (r.cik, r.date_removed) in opened
    }


class Sp500Delistings(Source):
    name = "sp500-delistings"
    description = "When S&P 500 members that left the index stopped trading, and why (SEC Form 25 and 15 filings)"
    write_mode = WriteMode.UPSERT
    # Sunday morning, after the Monday-to-Saturday SEC sources.
    schedule = "0 6 * * 0"
    # Mergers close and Form 25s arrive within a year of the exit: a routine
    # run re-reads the stays that ended in the last two years.
    lookback_days = 730

    table = TableSpec(
        schema="prices",
        name="sp500_delistings",
        columns=(
            Column("ticker", "TEXT", nullable=False),
            Column("date_added", "DATE", nullable=False),
            Column("date_removed", "DATE", nullable=False),
            Column("cik", "INTEGER"),
            Column("cik_source", "TEXT"),
            Column("status", "TEXT", nullable=False),
            Column("form", "TEXT"),
            Column("accession", "TEXT"),
            Column("filed", "DATE"),
            Column("exchange", "TEXT"),
            Column("security", "TEXT"),
            Column("rule", "TEXT"),
            Column("reason", "TEXT"),
            Column("url", "TEXT"),
        ),
        primary_key=("ticker", "date_added"),
        indexes=(("date_removed",), ("cik",)),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        client = SecClient()
        stays = self._stays_with_ciks(client)
        ended = stays[stays["date_removed"].notna()]
        if not window.full and window.start is not None:
            ended = ended[ended["date_removed"] >= window.start]
        changed = symbol_changes(stays)
        today_ciks = set(client.ticker_to_cik().values())

        rows = []
        for cik, group in ended.groupby("cik", dropna=False):
            stays_of_cik = group.to_dict("records")
            if pd.isna(cik):
                rows.extend(classify(s, None, [], {}, False, False) for s in stays_of_cik)
                continue
            cik = int(cik)
            lo = min(s["date_removed"] for s in stays_of_cik) - BEFORE
            hi = max(s["date_removed"] for s in stays_of_cik) + AFTER
            pages = self._pages(client, cik, lo, hi)
            filings = [f for f in filings_of(pages, cik) if lo <= f["filed"] <= hi]
            reported = last_report(pages)
            form25 = {
                f["accession"]: parse_form25(client.get_text(document_url(f)) or "")
                for f in filings
                if f["form"] in DELISTING_FORMS and f["document"].endswith(".xml")
            }
            for s in stays_of_cik:
                key = (s["ticker"], s["date_added"])
                rows.append(classify(s, cik, filings, form25, key in changed, cik in today_ciks, reported))
        frame = pd.DataFrame(rows, columns=self.table.column_names)
        frame["cik"] = frame["cik"].astype("Int64")
        logger.info("%d ended stays: %s", len(frame), frame["status"].value_counts().to_dict())
        return frame

    def _stays_with_ciks(self, client: SecClient) -> pd.DataFrame:
        stays = sp500_membership.load()
        stays = stays[stays["as_of"] == stays["as_of"].max()][["ticker", "date_added", "date_removed"]]
        stays = stays.merge(load_ciks(), on=["ticker", "date_added"], how="left")
        missing = stays["cik"].isna() & stays["cik_source"].isna()
        if missing.any():
            today = client.ticker_to_cik()
            for i in stays.index[missing]:
                cik = today.get(normalize_ticker(stays.at[i, "ticker"]))
                if cik is not None:
                    stays.at[i, "cik"] = cik
                    stays.at[i, "cik_source"] = "edgar-ticker-now"
        return stays.reset_index(drop=True)

    @staticmethod
    def _pages(client: SecClient, cik: int, lo: date, hi: date) -> List[dict]:
        """The CIK's submissions pages: the recent one, and the older ones
        that overlap [lo, hi]."""
        payload = client.get_json(SUBMISSIONS_URL.format(cik=cik))
        if payload is None:
            return []
        pages = [payload["filings"]["recent"]]
        for extra in payload["filings"].get("files", []):
            start, end = date.fromisoformat(extra["filingFrom"]), date.fromisoformat(extra["filingTo"])
            if start <= hi and end >= lo:
                page = client.get_json(SUBMISSIONS_PAGE_URL.format(name=extra["name"]))
                if page is not None:
                    pages.append(page)
        return pages
