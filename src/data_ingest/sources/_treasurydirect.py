"""TreasuryDirect: the download and the parsing shared by `treasury-prices`
and `treasury-auctions`.

Leading underscore so the registry's auto-discovery skips this module.

Two services of the same site, with different rules:

- **FedInvest historical prices**, a web form that gives one day as CSV
  (`FedInvest`). The form carries a token tied to the session's cookie; one
  token serves for as many days as wanted.
- **The securities API** (`auctions`), which TreasuryDirect documents for
  programs to use.

The site's robots.txt closes everything to crawlers other than its own search
engine, and asks that one to wait two seconds between requests. Its terms
allow material to be downloaded for personal, non-commercial use. So nothing
here runs on a schedule, and requests are two seconds apart (`PAUSE_S`). See
docs/sources.md, "Treasury prices and auctions".
"""

from __future__ import annotations

import csv
import io
import logging
import re
import time
from datetime import date, datetime
from typing import Callable, List, Optional

import requests

logger = logging.getLogger("data_ingest.treasurydirect")

PRICES_URL = "https://www.treasurydirect.gov/GA-FI/FedInvest/"
AUCTIONS_URL = "https://www.treasurydirect.gov/TA_WS/securities/search"
#: Between two requests: what robots.txt asks of the site's own crawler.
PAUSE_S = 2.0
#: A failed request is made again on a new session (the old one may have
#: expired), after these pauses; then it is an error.
RETRY_PAUSES_S = (10.0, 60.0)
_TIMEOUT_S = 60

_TOKEN = re.compile(r'name="_csrf" value="([^"]+)"')
_CUSIP = re.compile(r"[0-9A-Z]{9}")
_FIELDS = ("cusip", "security_type", "coupon", "maturity", "call_date", "buy", "sell", "end_of_day")


class FedInvest:
    """One session on the historical prices form."""

    def __init__(self, session: Optional[requests.Session] = None, sleep: Callable[[float], None] = time.sleep):
        self._session = session or requests.Session()
        self._sleep = sleep
        self._token: Optional[str] = None
        self._last: Optional[tuple] = None

    def _open(self) -> str:
        response = self._session.get(PRICES_URL + "selectSecurityPriceDate", timeout=_TIMEOUT_S)
        response.raise_for_status()
        found = _TOKEN.findall(response.text)
        if not found:
            raise ValueError("FedInvest: no form token on the page, the site has changed")
        return found[-1]

    def _ask(self, day: date) -> requests.Response:
        if self._token is None:
            self._token = self._open()
        self._sleep(PAUSE_S)
        response = self._session.post(PRICES_URL + "securityPriceDetail", timeout=_TIMEOUT_S, data={
            "priceDateDay": str(day.day), "priceDateMonth": str(day.month), "priceDateYear": str(day.year),
            "fileType": "csv", "csv": "CSV FORMAT", "_csrf": self._token,
        })
        response.raise_for_status()
        # An expired session or a refused request answers with a web page.
        if "csv" not in response.headers.get("content-type", ""):
            raise ValueError(f"FedInvest: {day} did not come back as a CSV")
        return response

    def day(self, day: date) -> str:
        """The CSV of `day`, empty when there is none (a weekend, a holiday,
        a day to come)."""
        for pause in RETRY_PAUSES_S:
            try:
                response = self._ask(day)
                break
            except (requests.RequestException, ValueError) as exc:
                logger.warning("FedInvest: %s, asking again in %.0f s", exc, pause)
                self._token = None
                self._sleep(pause)
        else:
            response = self._ask(day)
        text = response.text
        # The file does not say its day. Two days never have the same prices:
        # the same file twice means the form's date was ignored.
        if text.strip():
            if self._last is not None and self._last[0] != day and self._last[1] == text:
                raise ValueError(f"FedInvest: {day} has the very file of {self._last[0]}")
            self._last = (day, text)
        return text


def _date(raw: str) -> Optional[date]:
    return datetime.strptime(raw, "%m/%d/%Y").date() if raw else None


def _price(raw: str) -> Optional[float]:
    """Zero is how the file says "no price"."""
    value = float(raw)
    if not 0 <= value < 1000:
        raise ValueError(f"price {raw}")
    return value or None


def parse_prices(text: str, day: date) -> List[dict]:
    """The rows of one day's CSV, which has no header. Anything unexpected is
    an error that names the day and the line, never a row left out."""
    rows, seen = [], set()
    for number, record in enumerate(csv.reader(io.StringIO(text)), start=1):
        if not record:
            continue
        try:
            if len(record) != len(_FIELDS):
                raise ValueError(f"{len(record)} fields")
            raw = dict(zip(_FIELDS, (f.strip() for f in record)))
            if not _CUSIP.fullmatch(raw["cusip"]) or raw["cusip"] in seen:
                raise ValueError(f"CUSIP {raw['cusip']!r}")
            seen.add(raw["cusip"])
            kind = raw["security_type"].removeprefix("MARKET BASED ") or None
            maturity = _date(raw["maturity"])
            if maturity is not None and maturity < day:
                raise ValueError(f"matured on {maturity}")
            rows.append({
                "date": day,
                "cusip": raw["cusip"],
                "security_type": kind,
                # A fraction in the file. The files without a type give 0 for
                # every security: that is not a coupon.
                "coupon": round(float(raw["coupon"]) * 100, 8) if kind else None,
                "maturity": maturity,
                "call_date": _date(raw["call_date"]),
                "buy": _price(raw["buy"]),
                "sell": _price(raw["sell"]),
                "end_of_day": _price(raw["end_of_day"]),
            })
        except ValueError as exc:
            raise ValueError(f"FedInvest: {day}, line {number}: {exc}") from exc
    return rows


def _iso(raw: Optional[str]) -> Optional[date]:
    return date.fromisoformat(raw[:10]) if raw else None


def _number(raw: Optional[str]) -> Optional[float]:
    return float(raw) if raw else None


def parse_auctions(records: List[dict]) -> List[dict]:
    """One row per security and issue date, from the API's records."""
    return [{
        "cusip": r["cusip"],
        "issue_date": _iso(r["issueDate"]),
        "security_type": r["type"].upper(),
        "term": r["securityTerm"],
        "original_term": r["originalSecurityTerm"],
        "reopening": r["reopening"] == "Yes",
        "auction_date": _iso(r["competitiveAuctionCloseDate"]),
        "dated_date": _iso(r["datedDate"]),
        "maturity": _iso(r["maturityDate"]),
        "call_date": _iso(r["eligibleToCallDate"]),
        "coupon": _number(r["interestRate"]),
        "high_yield": _number(r["highYield"]),
        "high_price": _number(r["highPrice"]),
    } for r in records]


def auctions(kind: str) -> List[dict]:
    """The API's records of one type of security, its whole history."""
    response = requests.get(AUCTIONS_URL, params={"format": "json", "type": kind}, timeout=_TIMEOUT_S)
    response.raise_for_status()
    return response.json()
