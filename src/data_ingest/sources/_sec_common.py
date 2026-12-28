"""Shared plumbing for the SEC EDGAR sources (sec-fundamentals, sec-split-costs, sec-filings).

EDGAR is free and needs no key, but it has two rules, both enforced:

* every request carries a User-Agent naming who is asking, with a contact
  address ("Name email@example.com"); a request without one gets a 403.
  It comes from SEC_USER_AGENT so no address lives in this public repo;
* no more than ten requests per second, per host. `SecClient` spaces its
  requests well under that, and backs off on 429 and 5xx.

Leading underscore so the registry's auto-discovery skips this module.
"""

from __future__ import annotations

import logging
import time
from datetime import date
from typing import Dict, List, Optional

import pandas as pd
import requests

from ._constituents import sp500_members
from ..config import require

logger = logging.getLogger("data_ingest.sec_common")

TICKER_MAP_URL = "https://www.sec.gov/files/company_tickers.json"
COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
SUBMISSIONS_PAGE_URL = "https://data.sec.gov/submissions/{name}"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{document}"
#: A complete submission: its SGML header, then every document it holds.
SUBMISSION_TEXT_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession}.txt"
#: Every filing of a quarter, sorted by form type.
FORM_INDEX_URL = "https://www.sec.gov/Archives/edgar/full-index/{year}/QTR{quarter}/form.idx"

#: Seconds between two requests: ~7 per second, under the SEC's limit of 10.
MIN_INTERVAL = 0.15
MAX_RETRIES = 6
#: Before the second try, then doubled: 2, 4, 8, 16, 32 seconds. EDGAR answered
#: 502 four times in 12 seconds for one filing on 2026-12-28, and was fine later.
RETRY_BACKOFF_SECONDS = 2.0

#: The annual and quarterly reports, and their amendments. 20-F / 40-F
#: (foreign filers) are left out: the S&P 500 files 10-Ks.
REPORT_FORMS = ("10-K", "10-K/A", "10-Q", "10-Q/A")


def normalize_ticker(ticker: str) -> str:
    """One spelling for share classes: BRK.B, BRK-B and brk-b all -> BRK-B."""
    return ticker.strip().upper().replace(".", "-")


def sp500_tickers() -> List[str]:
    """Today's members of the S&P 500."""
    return sp500_members()


class EdgarUnavailable(RuntimeError):
    """EDGAR did not answer a request, after every retry."""


class SecClient:
    """A throttled, retrying GET against EDGAR, with the mandatory User-Agent."""

    def __init__(self, user_agent: Optional[str] = None, session: Optional[requests.Session] = None):
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "User-Agent": user_agent or require("SEC_USER_AGENT"),
                "Accept-Encoding": "gzip, deflate",
            }
        )
        self._last = 0.0

    def get_json(self, url: str) -> Optional[dict]:
        """The decoded body, or None for a 404 (a CIK with no XBRL facts)."""
        response = self._get(url)
        return None if response is None else response.json()

    def get_text(self, url: str, first_bytes: Optional[int] = None) -> Optional[str]:
        """The body as text (a filing's document), or None for a 404. With
        `first_bytes`, only its beginning (a Range request): the header of a
        complete submission, whose exhibits can weigh tens of megabytes."""
        headers = {"Range": f"bytes=0-{first_bytes - 1}"} if first_bytes else None
        response = self._get(url, headers)
        return None if response is None else response.text

    def get_bytes(self, url: str) -> Optional[bytes]:
        """The body as it is (an archive, an XML file that declares its own
        encoding), or None for a 404."""
        response = self._get(url)
        return None if response is None else response.content

    def _get(self, url: str, headers: Optional[Dict[str, str]] = None) -> Optional[requests.Response]:
        for attempt in range(1, MAX_RETRIES + 1):
            wait = MIN_INTERVAL - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                response = self.session.get(url, headers=headers, timeout=60)
            except requests.RequestException as exc:
                logger.warning("%s: %s (attempt %d)", url, exc, attempt)
            else:
                if response.status_code == 404:
                    return None
                if response.status_code == 403:
                    raise RuntimeError(
                        "EDGAR answered 403: SEC_USER_AGENT must name you and give a "
                        "contact address, e.g. 'Jane Doe jane@example.com'."
                    )
                if response.status_code < 400:
                    return response
                logger.warning("%s: HTTP %d (attempt %d)", url, response.status_code, attempt)
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_BACKOFF_SECONDS * 2 ** (attempt - 1))
        raise EdgarUnavailable(f"EDGAR request failed {MAX_RETRIES} times: {url}")

    def ticker_to_cik(self) -> Dict[str, int]:
        """Every ticker EDGAR knows, normalised, mapped to its CIK."""
        payload = self.get_json(TICKER_MAP_URL) or {}
        return {normalize_ticker(row["ticker"]): int(row["cik_str"]) for row in payload.values()}


#: XBRL financial statements began with the periods ended after 2009-06-15 (SEC
#: Release 33-9002): a member that left before has none.
XBRL_START = date(2009, 6, 15)


def past_companies(current: Dict[int, str], stays: pd.DataFrame, since: date = XBRL_START) -> Dict[int, str]:
    """{CIK: its tickers} of every company with a stay in the index that
    reaches `since`, those of today (`current`, as `resolve_ciks` gives them)
    included. `stays`: ticker, date_removed (None if open), cik.

    A ticker goes to one company only, today's holder, else the last member to
    have had it: a lookup by ticker must not mix two companies (Dow Chemical
    and today's DOW). A company whose every symbol went to another has "" and
    is found by its CIK (`prices.sp500_ciks`).
    """
    owner = {normalize_ticker(t): (cik, t) for cik, tickers in current.items() for t in tickers.split()}
    ciks = set(current)
    known = stays[stays["cik"].notna()]
    ends = known["date_removed"].map(lambda d: date.max if d is None or pd.isna(d) else d)
    for stay in known.assign(end=ends)[ends >= since].sort_values(["end", "ticker"], ascending=[False, True]).itertuples():
        ciks.add(int(stay.cik))
        owner.setdefault(normalize_ticker(stay.ticker), (int(stay.cik), stay.ticker))
    tickers: Dict[int, List[str]] = {cik: [] for cik in ciks}
    for cik, ticker in owner.values():
        tickers[cik].append(ticker)
    return {cik: " ".join(sorted(ts)) for cik, ts in tickers.items()}


def resolve_ciks(client: SecClient, tickers: List[str]) -> Dict[int, str]:
    """{CIK: its tickers} for the universe, one entry per company.

    A company can have several listed share classes in the universe (GOOG and
    GOOGL, FOX and FOXA): it is fetched once, and its rows carry every one of
    those tickers, space-separated in sorted order ("GOOG GOOGL"), so a lookup
    by either finds it. A ticker EDGAR does not list (an ETF, a delisted or
    acquired company still in the list) is logged and skipped.
    """
    known = client.ticker_to_cik()
    by_cik: Dict[int, List[str]] = {}
    for ticker in tickers:
        cik = known.get(normalize_ticker(ticker))
        if cik is None:
            logger.warning("No CIK for %s; skipped", ticker)
        else:
            by_cik.setdefault(cik, []).append(ticker)
    return {cik: " ".join(sorted(set(ts))) for cik, ts in by_cik.items()}
