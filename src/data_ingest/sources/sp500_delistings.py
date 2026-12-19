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
- **Form 8-K12B / 8-K12G3**, the notice of a new registrant that it succeeds
  to another under Rule 12g-3, from EDGAR's quarterly form index: it tells a
  reorganisation into a new holding company, or a move of the legal seat,
  from a takeover.
- **Form 8-A12B**, the registration of a class on an exchange.
- The submissions JSON of each company, which lists its filings.
- For a bank that files with its bank regulator and not with the SEC, the
  FDIC's list of failed banks (`FDIC_FAILURES`).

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
| `reorganised`   | a Form 25 on its common stock, and a successor's 8-K12B within 30 days of it: the shares went on trading as those of a new registrant (HollyFrontier -> HF Sinclair) |
| `delisted`      | a Form 25 / 25-NSE on its common stock (or a class it does not name), or a bank failure |
| `deregistered`  | no Form 25, a Form 15: the registration ended                            |
| `still_trading` | none of those, and the company filed a 10-K or 10-Q more than 90 days after it left, or has a ticker in EDGAR's map today |
| `not_found`     | the CIK is known, none of the above                                      |
| `no_cik`        | the company could not be identified                                      |

A `reorganised` row carries the successor's notice (`form` 8-K12B, `rule`
12g-3, `reason` succession): the successor's CIK is in `url`. Only a
succession of one company counts (Rule 12g-3(a)); a consolidation of two
(12g-3(c) and (d), such as Medco into Express Scripts) stays a merger, even where one
share became one share (Dow into DowDuPont). A new holding company made only
to be sold the next day is a merger too, but its notice does not say so in a
form a program can rely on: such notices are listed by hand
(`TAKEOVER_STEPS`, Albertsons in 2006), so read a new `reorganised` row once.

A Form 25 can also move a listing without ending it. The issuer's withdrawal
under 12d2-2(c) is not read as a delisting when the company went on filing
its reports and either registered the class on another exchange within
15 days (Xerox, from the NYSE to Nasdaq in 2021) or withdrew from a regional
exchange where it had a second listing (R.R. Donnelley, Chicago, 2013). Such a
stay is `still_trading`, with that Form 25 in `form`, `filed` and `url`.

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
- A succession is `reorganised` whatever the holders were offered besides the
  new shares: those of Sprint (2013) and Paramount (2025) could take cash.
- A change of capital under the same CIK is a Form 25 `substituted` with no
  notice of succession: MetroPCS becoming T-Mobile US (TMUS, 2013) reads
  `delisted` although the shares went on trading.
- **Changes of symbol before 2019 are not in the membership**: its base file
  writes the whole stay under the later symbol (ANTM from 2002, WellPoint's
  WLP then), so no stay ends on one and there is nothing to pair. Those it
  does write are `symbol_change`.
- A bank that files with its bank regulator is here only if it failed, in
  `FDIC_FAILURES`; its CIK stays empty.
- A Form 25 filed on paper (before 2006) has no text on EDGAR: `rule`,
  `reason`, `exchange` and `security` are empty.
"""

from __future__ import annotations

import html
import logging
import re
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from typing import Dict, Iterable, List, Optional, Sequence, Set

import pandas as pd

from ..config import DATA_DIR
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode
from . import sp500_membership
from ._sec_common import (
    ARCHIVE_URL,
    FORM_INDEX_URL,
    SUBMISSION_TEXT_URL,
    SUBMISSIONS_PAGE_URL,
    SUBMISSIONS_URL,
    SecClient,
    normalize_ticker,
)

logger = logging.getLogger("data_ingest.sp500_delistings")

CIKS_FILE = DATA_DIR / "sp500_ciks.csv"

DELISTING_FORMS = ("25-NSE", "25")
DEREGISTRATION_FORMS = ("15-12B", "15-12G", "15-15D")
SUCCESSION_FORMS = ("8-K12B", "8-K12G3")
LISTING_FORM = "8-A12B"
REPORT_FORMS = ("10-K", "10-Q", "10-K405", "20-F", "40-F")
BEFORE = timedelta(days=30)
AFTER = timedelta(days=365)
#: A company still filing its reports this long after it left the index
#: had not stopped trading when it left.
STILL_REPORTING = timedelta(days=90)
#: How far a successor's notice may be from the old class's Form 25. The notice
#: is due within four business days of the succession, and the exchange's
#: Form 25 can lag it: 17 days for Noble's move to Switzerland in 2009.
SUCCESSION_NEAR = timedelta(days=30)
#: A move between exchanges files both forms around the same day (Xerox, 2021:
#: the same one).
MOVE_NEAR = timedelta(days=15)
#: A notice of succession is a short first document; its exhibits follow.
SUCCESSION_BYTES = 400_000

#: Banks whose reports went to the FDIC under section 12(i) of the Exchange
#: Act, so that EDGAR has neither their CIK nor a Form 25, and which failed
#: while in the index: ticker -> (the day the bank was closed, its FDIC
#: certificate). From the FDIC's public list of failures (api.fdic.gov/banks/
#: failures), read on 2026-12-19.
FDIC_FAILURES = {
    "SBNY": (date(2023, 3, 12), 57053),  # Signature Bank, New York
    "FRC": (date(2023, 5, 1), 59017),  # First Republic Bank, San Francisco
}
FDIC_FAILURE_URL = "https://api.fdic.gov/banks/failures?filters=CERT:{cert}&format=json"

REASONS = {"a1": "redeemed", "a2": "redeemed", "a3": "substituted", "a4": "extinguished", "b": "exchange", "c": "issuer"}
_RULE = re.compile(r"12d2-2\s*\(([abc])\)(?:\s*\((\d)\))?")
_COMMON = re.compile(r"common|ordinary", re.I)
_NOT_COMMON = re.compile(r"preferred|note|debenture|bond|warrant|right|unit|%|\bdue\b|trust\b|linked|matur", re.I)
_SHARES = re.compile(r"share|stock", re.I)
#: A note or a preferred class can name the common stock it is linked to.
_LINKED_TO = re.compile(r"linked to|matur|\bdue\b|preference|%", re.I)
#: The classes a Form 25 lists, and one that buys or converts into the common
#: stock it names ("Warrants to purchase 0.57 of a share of common stock").
_CLASSES = re.compile(r"[;&]|\band\b", re.I)
_BUYS_COMMON = re.compile(r"\b(?:warrants?|rights?|options?|units?|convertible|exchangeable)\b.*?(?:common|ordinary)", re.I | re.S)
_REGIONAL_EXCHANGE = re.compile(r"chicago|boston|pacific|philadelphia|cincinnati|national stock exchange", re.I)
_EXCHANGE = re.compile(r"((?:the )?(?:new york|nasdaq|american|nyse|chicago|boston|pacific|philadelphia|cincinnati|national)"
                       r"[\w ]*?(?:exchange|market)(?:,? (?:llc|inc\.?))?)", re.I)
#: The box an issuer ticks on its Form 25, and the empty ones around it.
_TICKED = re.compile(r"(?:\[\s*x\s*\]|\bx\b|[\u2612\u2611\u00fe\u00fd])\s*(?:pursuant to\s*)?17 CFR 240\.12d2-2\s*\(([abc])\)(?:\s*\((\d)\))?",
                     re.I)
_RULE_12G3 = re.compile(r"12g-3(?:\s*\(([a-f])\))?", re.I)
_SHARES_REGISTERED = re.compile(r"\b(?:shares?|stock|ADSs?)\b[^.;]{0,250}?\bdeemed (?:to be )?registered", re.I)
#: Notices of a succession that was a step of a takeover, read by hand. New
#: Albertsons replaced Albertsons on 2006-06-01 and was sold to Supervalu the
#: day after ("if the Sale is not completed, the shares will be listed").
TAKEOVER_STEPS = {"0000950152-06-004878"}

_LEGAL_FORMS = {"the", "inc", "incorporated", "corp", "corporation", "co", "company", "companies", "ltd", "limited", "plc", "llc",
                "lp", "nv", "sa", "ag", "new", "de", "n", "v"}
_INDEX_LINE = re.compile(r"^(\S+)\s+(.*?)\s+(\d+)\s+(\d{4}-\d{2}-\d{2})\s+(\S+)\s*$")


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


def _plain(text: str) -> str:
    """A filing's text without markup, on one line."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text))).strip()


def parse_issuer_form25(text: str) -> Dict[str, Optional[str]]:
    """The same from a Form 25 filed by the issuer, a page of text: the
    exchange and the class are above their captions, the rule is the box
    ticked. Empty for a form filed on paper, of which EDGAR has no text."""
    plain = _plain(text)
    exchange = security = rule = reason = None
    issuer, found, rest = plain.partition("(Exact name of Issuer")
    if found:
        named = _EXCHANGE.findall(issuer)
        exchange = named[-1].strip() if named else None
        address = rest.partition("principal executive offices)")[2]
        security = address.partition("(Description")[0].strip(" -_") or None
    match = _TICKED.search(plain)
    if match:
        part, number = match.group(1).lower(), match.group(2) or ""
        rule = f"12d2-2({part})" + (f"({number})" if number else "")
        reason = REASONS.get(part + number) or REASONS.get(part)
    return {"exchange": exchange, "security": security, "rule": rule, "reason": reason}


def is_common(security: Optional[str]) -> bool:
    """Whether a Form 25's class is the common stock: it names it ("Common
    stock and preferred stock" does), or names shares and nothing else. An
    unnamed class counts."""
    if not security:
        return True
    if _LINKED_TO.search(security) and not re.match(r"\W*common", security, re.I):
        return False
    if _COMMON.search(security):
        return any(_COMMON.search(c) and not _BUYS_COMMON.search(c) for c in _CLASSES.split(security))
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


def listing_dates(pages: Iterable[dict]) -> List[date]:
    """When the company registered a class on an exchange (Form 8-A12B)."""
    return [
        date.fromisoformat(page["filingDate"][i])
        for page in pages
        for i, form in enumerate(page.get("form", []))
        if form == LISTING_FORM
    ]


def names_on(company: dict, day: date) -> List[str]:
    """The names a company's submissions give it around `day` (a succession
    can come with a change of name, dated a few days off)."""
    names = [
        former["name"]
        for former in company.get("formerNames", [])
        if former.get("from") and former.get("to")
        and former["from"][:10] <= (day + SUCCESSION_NEAR).isoformat()
        and former["to"][:10] >= (day - SUCCESSION_NEAR).isoformat()
    ]
    return names + [company["name"]] if company.get("name") else names


def succession_notices(index: str) -> List[dict]:
    """The notices of succession in a quarter's form index."""
    rows = []
    for line in index.splitlines():
        match = _INDEX_LINE.match(line) if line.startswith(SUCCESSION_FORMS) else None
        if match and match.group(1) in SUCCESSION_FORMS:
            rows.append({
                "form": match.group(1), "name": match.group(2), "cik": int(match.group(3)),
                "filed": date.fromisoformat(match.group(4)),
                "accession": match.group(5).rsplit("/", 1)[-1].removesuffix(".txt"),
            })
    return rows


def _name_pattern(name: str) -> Optional[str]:
    """What identifies a company in a text: the first two words of its name,
    legal form left out. One word is not enough when there are two: "Time" of
    Time Warner is in "Effective Time", "National" of National City in many
    names. A name of three letters proves nothing ("CA" is California)."""
    words = [w for w in re.findall(r"[A-Za-z0-9]+", name) if w.lower() not in _LEGAL_FORMS][:2]
    if not words or len("".join(words)) <= 3:
        return None
    return r"\b" + r"\W+".join(map(re.escape, words)) + r"\b"


def succeeds(notice_name: str, text: str, old_names: Sequence[str]) -> bool:
    """Whether a notice of succession says that the registrant `notice_name`
    takes the place of the company once named `old_names`, its shares being
    deemed registered.

    Rule 12g-3(a) is the succession of one issuer; (c) and (d) that of two or
    more, a merger. What is deemed registered must be shares: a buyer also
    files this form for the notes it takes over (Integrys's, by Wisconsin
    Energy). And the notice must be about this company: its name is the
    registrant's, or the text has it and says "successor issuer to" its first
    word. Being named near the rule is not enough: Wachovia was, as Mednax's
    lender, the week Wells Fargo bought it."""
    plain = _plain(text.partition("</DOCUMENT>")[0])
    cited = list(_RULE_12G3.finditer(plain))
    if not cited or any((m.group(1) or "").lower() in ("c", "d") for m in cited):
        return False
    if not _SHARES_REGISTERED.search(plain):
        return False
    for old in old_names:
        pattern = _name_pattern(old)
        if pattern is None:
            continue
        if re.search(pattern, notice_name, re.I):
            return True
        first = pattern.split(r"\W+")[0].removesuffix(r"\b") + r"\b"
        if re.search(pattern, plain, re.I) and re.search(r"successor (?:issuer )?(?:to|of) " + first, plain, re.I):
            return True
    return False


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


def submission_url(filing: dict) -> str:
    return SUBMISSION_TEXT_URL.format(cik=filing["cik"], accession=filing["accession"])


def moves_listing(filing: dict, details: dict, reported: Optional[date], listed: Sequence[date]) -> bool:
    """Whether an issuer's withdrawal from an exchange left its stock trading
    on another: it still filed its reports well after, and it registered the
    class elsewhere at the same time or left a regional exchange."""
    if details.get("reason") != "issuer" or reported is None or reported <= filing["filed"] + STILL_REPORTING:
        return False
    elsewhere = any(abs(day - filing["filed"]) <= MOVE_NEAR for day in listed)
    return elsewhere or bool(_REGIONAL_EXCHANGE.search(details.get("exchange") or ""))


def classify(
    stay: dict,
    cik: Optional[int],
    filings: List[dict],
    form25: Dict[str, Dict[str, Optional[str]]],
    symbol_changed: bool,
    has_ticker_today: bool,
    reported: Optional[date] = None,
    listed: Sequence[date] = (),
    successions: Optional[Dict[str, dict]] = None,
) -> dict:
    """The row of one ended stay. `filings` are its CIK's Form 25 and 15
    filings, `form25` the parsed Form 25 documents by accession, `reported`
    the date of its latest 10-K or 10-Q, `listed` its Form 8-A12B dates,
    `successions` the successor's notice by accession of the Form 25 it
    explains."""
    row = {
        "ticker": stay["ticker"], "date_added": stay["date_added"], "date_removed": stay["date_removed"],
        "cik": cik, "cik_source": stay.get("cik_source"), "status": None, "form": None, "accession": None,
        "filed": None, "exchange": None, "security": None, "rule": None, "reason": None, "url": None,
    }
    lo, hi = stay["date_removed"] - BEFORE, stay["date_removed"] + AFTER
    if cik is None:
        row["status"] = "no_cik"
        closed, cert = FDIC_FAILURES.get(stay["ticker"], (None, None))
        if closed is not None and lo <= closed <= hi:
            row.update(status="delisted", filed=closed, reason="bank_failure", url=FDIC_FAILURE_URL.format(cert=cert))
        return row
    if symbol_changed:
        row["status"] = "symbol_change"
        return row
    moved = None
    inside = [f for f in filings if lo <= f["filed"] <= hi]
    for f in inside:
        if f["form"] not in DELISTING_FORMS:
            continue
        details = form25.get(f["accession"], {})
        if not is_common(details.get("security")):
            continue
        notice = (successions or {}).get(f["accession"])
        if notice:
            row.update(status="reorganised", form=notice["form"], accession=notice["accession"], filed=notice["filed"],
                       rule="12g-3", reason="succession", url=submission_url(notice))
            return row
        if moves_listing(f, details, reported, listed):
            moved = moved or (f, details)
            continue
        row.update(status="delisted", form=f["form"], accession=f["accession"], filed=f["filed"], url=document_url(f),
                   **{k: details.get(k) for k in ("exchange", "security", "rule", "reason")})
        return row
    for f in inside:
        if f["form"] in DEREGISTRATION_FORMS:
            row.update(status="deregistered", form=f["form"], accession=f["accession"], filed=f["filed"], url=document_url(f))
            return row
    if moved:
        f, details = moved
        row.update(form=f["form"], accession=f["accession"], filed=f["filed"], url=document_url(f),
                   **{k: details.get(k) for k in ("exchange", "security", "rule", "reason")})
    still = moved is not None or has_ticker_today or (reported is not None and reported > stay["date_removed"] + STILL_REPORTING)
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


class _Successions:
    """The notices of succession around a date, each quarter's index and each
    notice read once."""

    def __init__(self, client: SecClient):
        self._client = client
        self._quarters: Dict[tuple, List[dict]] = {}
        self._texts: Dict[str, str] = {}

    def of(self, old_names: Sequence[str], day: date) -> Optional[dict]:
        """The notice that succeeds to `old_names` near `day`, the closest."""
        lo, hi = day - SUCCESSION_NEAR, day + SUCCESSION_NEAR
        quarters = sorted({(d.year, (d.month - 1) // 3 + 1) for d in (lo, day, hi)})
        near = [n for quarter in quarters for n in self._quarter(*quarter) if lo <= n["filed"] <= hi]
        for notice in sorted(near, key=lambda n: (abs(n["filed"] - day), n["accession"])):
            if notice["accession"] not in TAKEOVER_STEPS and succeeds(notice["name"], self._text(notice), old_names):
                return notice
        return None

    def _quarter(self, year: int, quarter: int) -> List[dict]:
        if (year, quarter) not in self._quarters:
            index = None
            if date(year, 3 * quarter - 2, 1) <= date.today():
                index = self._client.get_text(FORM_INDEX_URL.format(year=year, quarter=quarter))
            self._quarters[year, quarter] = succession_notices(index or "")
        return self._quarters[year, quarter]

    def _text(self, notice: dict) -> str:
        if notice["accession"] not in self._texts:
            self._texts[notice["accession"]] = self._client.get_text(submission_url(notice), SUCCESSION_BYTES) or ""
        return self._texts[notice["accession"]]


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

        notices = _Successions(client)

        rows = []
        for cik, group in ended.groupby("cik", dropna=False):
            stays_of_cik = group.to_dict("records")
            if pd.isna(cik):
                rows.extend(classify(s, None, [], {}, False, False) for s in stays_of_cik)
                continue
            cik = int(cik)
            lo = min(s["date_removed"] for s in stays_of_cik) - BEFORE
            hi = max(s["date_removed"] for s in stays_of_cik) + AFTER
            company, pages = self._company(client, cik, lo, hi)
            filings = [f for f in filings_of(pages, cik) if lo <= f["filed"] <= hi]
            reported = last_report(pages)
            listed = listing_dates(pages)
            form25, successions = {}, {}
            for f in filings:
                if f["form"] not in DELISTING_FORMS or not f["document"]:
                    continue
                parse = parse_form25 if f["document"].endswith(".xml") else parse_issuer_form25
                details = form25[f["accession"]] = parse(client.get_text(document_url(f)) or "")
                if is_common(details["security"]) and details["reason"] in ("substituted", "extinguished", None):
                    notice = notices.of(names_on(company, f["filed"]), f["filed"])
                    if notice:
                        successions[f["accession"]] = notice
            for s in stays_of_cik:
                key = (s["ticker"], s["date_added"])
                rows.append(classify(s, cik, filings, form25, key in changed, cik in today_ciks, reported,
                                     listed, successions))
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
    def _company(client: SecClient, cik: int, lo: date, hi: date) -> tuple:
        """The CIK's submissions JSON, and its pages of filings: the recent
        one, and the older ones that overlap [lo, hi]."""
        payload = client.get_json(SUBMISSIONS_URL.format(cik=cik))
        if payload is None:
            return {}, []
        pages = [payload["filings"]["recent"]]
        for extra in payload["filings"].get("files", []):
            start, end = date.fromisoformat(extra["filingFrom"]), date.fromisoformat(extra["filingTo"])
            if start <= hi and end >= lo:
                page = client.get_json(SUBMISSIONS_PAGE_URL.format(name=extra["name"]))
                if page is not None:
                    pages.append(page)
        return payload, pages
