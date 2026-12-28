"""sec-fundamentals and sec-filings: the parsers on trimmed EDGAR payloads, the
client's throttling and error handling, and the table contracts. The `network`
test at the bottom asks EDGAR for real (needs SEC_USER_AGENT)."""

import os
from datetime import date

import pandas as pd
import pytest

from data_ingest.core.source import Window
from data_ingest.sources import _sec_common as sec
from data_ingest.sources import sec_filings, sec_fundamentals
from data_ingest.sources.sec_filings import SecFilings, parse_filings
from data_ingest.sources.sec_fundamentals import CONCEPTS, SecFundamentals, parse_company_facts

FACTS = {
    "cik": 320193,
    "entityName": "Apple Inc.",
    "facts": {
        "dei": {
            "EntityCommonStockSharesOutstanding": {
                "units": {
                    "shares": [
                        {"end": "2024-10-18", "val": 15115823000, "accn": "0000320193-24-000123",
                         "fy": 2024, "fp": "FY", "form": "10-K", "filed": "2024-11-01"},
                    ]
                }
            }
        },
        "us-gaap": {
            "Assets": {
                "units": {
                    "USD": [
                        {"end": "2024-09-28", "val": 364980000000, "accn": "0000320193-24-000123",
                         "fy": 2024, "fp": "FY", "form": "10-K", "filed": "2024-11-01",
                         "frame": "CY2024Q3I"},
                        # An 8-K is not a report: dropped.
                        {"end": "2024-09-28", "val": 1, "accn": "0000320193-24-000999",
                         "fy": 2024, "fp": "FY", "form": "8-K", "filed": "2024-11-02"},
                    ]
                }
            },
            "NetIncomeLoss": {
                "units": {
                    "USD": [
                        {"start": "2022-09-25", "end": "2023-09-30", "val": 96995000000,
                         "accn": "0000320193-23-000106", "fy": 2023, "fp": "FY", "form": "10-K",
                         "filed": "2023-11-03"},
                        # The same period restated in the next 10-K: kept as its own row.
                        {"start": "2022-09-25", "end": "2023-09-30", "val": 96995000000,
                         "accn": "0000320193-24-000123", "fy": 2024, "fp": "FY", "form": "10-K",
                         "filed": "2024-11-01"},
                    ]
                }
            },
            # Not in CONCEPTS: ignored.
            "SomethingExotic": {"units": {"USD": [
                {"end": "2024-09-28", "val": 5, "accn": "x", "form": "10-K", "filed": "2024-11-01"}
            ]}},
        },
    },
}

SUBMISSIONS = {
    "cik": "320193",
    "name": "Apple Inc.",
    "sic": "3571",
    "sicDescription": "Electronic Computers",
    "filings": {
        "recent": {
            "accessionNumber": ["0000320193-24-000123", "0000320193-24-000120", "0000320193-24-000081"],
            "filingDate": ["2024-11-01", "2024-10-31", "2024-08-02"],
            "reportDate": ["2024-09-28", "", "2024-06-29"],
            "form": ["10-K", "8-K", "10-Q"],
            "primaryDocument": ["aapl-20240928.htm", "a8-k.htm", "aapl-20240629.htm"],
        },
        "files": [],
    },
}


def test_facts_keep_chosen_concepts_and_report_forms_only():
    rows = list(parse_company_facts(FACTS, "AAPL"))
    concepts = sorted({(r[2], r[3]) for r in rows})
    assert concepts == [
        ("dei", "EntityCommonStockSharesOutstanding"),
        ("us-gaap", "Assets"),
        ("us-gaap", "NetIncomeLoss"),
    ]
    assert all(r[11] == "10-K" for r in rows)


def test_instant_and_duration_facts():
    rows = {(r[3], r[13]): r for r in parse_company_facts(FACTS, "AAPL")}
    assets = rows[("Assets", "0000320193-24-000123")]
    assert assets[5] is None and assets[6] == date(2024, 9, 28) and assets[7] == 0
    assert assets[14] == "CY2024Q3I"
    income = rows[("NetIncomeLoss", "0000320193-23-000106")]
    assert income[5] == date(2022, 9, 25) and income[7] == 370


def test_restatements_are_separate_rows_and_filed_since_filters():
    income = [r for r in parse_company_facts(FACTS, "AAPL") if r[3] == "NetIncomeLoss"]
    assert len(income) == 2
    recent = list(parse_company_facts(FACTS, "AAPL", filed_since=date(2024, 1, 1)))
    assert {r[13] for r in recent} == {"0000320193-24-000123"}


def test_fetch_builds_a_frame_matching_the_table(monkeypatch):
    monkeypatch.setenv("SEC_TICKERS", "AAPL")

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def get_json(self, url):
            assert url == sec.COMPANY_FACTS_URL.format(cik=320193)
            return FACTS

    monkeypatch.setattr(sec_fundamentals, "SecClient", FakeClient)
    monkeypatch.setattr(sec_fundamentals, "resolve_ciks", lambda client, tickers: {320193: "AAPL"})
    frame = SecFundamentals().fetch(Window.everything())
    assert list(frame.columns) == SecFundamentals.table.column_names
    assert len(frame) == 4
    assert str(frame["fiscal_year"].dtype) == "Int64"
    assert not frame.duplicated(subset=list(SecFundamentals.table.primary_key)).any()


def test_the_lines_of_a_cost_are_kept_for_their_company_only(monkeypatch):
    monkeypatch.setenv("SEC_TICKERS", "CDNS OTHER")
    line = {"start": "2011-01-02", "end": "2011-12-31", "val": 81, "form": "10-K", "filed": "2012-02-24",
            "accn": "a", "fy": 2011, "fp": "FY"}

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def get_json(self, url):
            cik = 813672 if url == sec.COMPANY_FACTS_URL.format(cik=813672) else 1
            return {"cik": cik, "facts": {"us-gaap": {"TechnologyServicesCosts": {"units": {"USD": [line]}}}}}

    monkeypatch.setattr(sec_fundamentals, "SecClient", FakeClient)
    monkeypatch.setattr(sec_fundamentals, "resolve_ciks", lambda client, tickers: {813672: "CDNS", 1: "OTHER"})
    frame = SecFundamentals().fetch(Window.everything())
    assert list(zip(frame["cik"], frame["concept"])) == [(813672, "TechnologyServicesCosts")]


def test_a_company_without_stored_history_gets_all_of_it_on_a_routine_run(monkeypatch):
    """A company that joined the index since the last --full: a routine run
    keeps its every filing, not only the window's."""
    monkeypatch.setenv("SEC_TICKERS", "AAPL")

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def get_json(self, url):
            return FACTS

    monkeypatch.setattr(sec_fundamentals, "SecClient", FakeClient)
    monkeypatch.setattr(sec_fundamentals, "resolve_ciks", lambda client, tickers: {320193: "AAPL"})
    window = Window(start=date(2024, 1, 1), end=date(2024, 12, 31))
    recent = SecFundamentals().fetch(window, with_history={320193})
    assert set(recent["accession"]) == {"0000320193-24-000123"}
    whole = SecFundamentals().fetch(window, with_history=set())
    assert len(whole) == 4 and len(whole) > len(recent)


def test_filings_parser_keeps_reports_and_builds_the_document_url():
    rows = list(parse_filings(SUBMISSIONS["filings"]["recent"], SUBMISSIONS, "AAPL"))
    assert [r[3] for r in rows] == ["10-K", "10-Q"]
    ten_k = rows[0]
    assert ten_k[4] == date(2024, 11, 1) and ten_k[5] == date(2024, 9, 28)
    assert ten_k[6] == (
        "https://www.sec.gov/Archives/edgar/data/320193/000032019324000123/aapl-20240928.htm"
    )
    assert ten_k[7:] == ("Apple Inc.", "3571", "Electronic Computers")
    since = list(parse_filings(SUBMISSIONS["filings"]["recent"], SUBMISSIONS, "AAPL", date(2024, 9, 1)))
    assert [r[3] for r in since] == ["10-K"]


def test_filings_fetch(monkeypatch):
    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def get_json(self, url):
            return SUBMISSIONS

    monkeypatch.setattr(sec_filings, "SecClient", FakeClient)
    monkeypatch.setattr(sec_filings, "resolve_ciks", lambda client, tickers: {320193: "AAPL"})
    frame = SecFilings().fetch(Window.everything())
    assert list(frame.columns) == SecFilings.table.column_names
    assert len(frame) == 2


def test_ticker_normalisation_and_resolution():
    assert sec.normalize_ticker("brk.b") == "BRK-B"

    class FakeClient:
        def ticker_to_cik(self):
            return {"BRK-B": 1067983, "GOOGL": 1652044, "GOOG": 1652044}

    # One entry per company, every share class listed; unknown tickers dropped.
    assert sec.resolve_ciks(FakeClient(), ["BRK.B", "GOOGL", "GOOG", "NOPE"]) == {
        1067983: "BRK.B",
        1652044: "GOOG GOOGL",
    }


def test_universe_is_todays_sp500_members():
    tickers = sec.sp500_tickers()
    assert "AAPL" in tickers and 480 <= len(tickers) <= 520
    assert not any(t.startswith("^") or t.endswith("=F") or t.endswith("-USD") for t in tickers)


class _Response:
    def __init__(self, status, body=None):
        self.status_code = status
        self.text = ""
        self._body = body

    def json(self):
        return self._body


class _Session:
    def __init__(self, responses):
        self.headers = {}
        self.responses = list(responses)
        self.sent = []

    def get(self, url, headers=None, timeout=None):
        self.sent.append(headers)
        return self.responses.pop(0)


def test_client_retries_then_succeeds_and_maps_404_to_none(monkeypatch):
    monkeypatch.setattr(sec.time, "sleep", lambda s: None)
    client = sec.SecClient("Test test@example.com", _Session([_Response(503), _Response(200, {"a": 1}), _Response(404)]))
    assert client.session.headers["User-Agent"] == "Test test@example.com"
    assert client.get_json("u") == {"a": 1}
    assert client.get_json("u") is None


def test_client_waits_longer_after_each_failure_then_gives_up(monkeypatch):
    waits = []
    monkeypatch.setattr(sec, "MIN_INTERVAL", 0)
    monkeypatch.setattr(sec.time, "sleep", waits.append)
    client = sec.SecClient("x", _Session([_Response(502)] * sec.MAX_RETRIES))
    with pytest.raises(sec.EdgarUnavailable):
        client.get_bytes("u")
    assert waits == [2, 4, 8, 16, 32]


def test_client_asks_for_the_beginning_of_a_document_only(monkeypatch):
    monkeypatch.setattr(sec.time, "sleep", lambda s: None)
    session = _Session([_Response(206), _Response(206)])
    client = sec.SecClient("x", session)
    client.get_text("u", first_bytes=6000)
    client.get_text("u")
    assert session.sent == [{"Range": "bytes=0-5999"}, None]


def test_client_explains_a_403(monkeypatch):
    monkeypatch.setattr(sec.time, "sleep", lambda s: None)
    client = sec.SecClient("x", _Session([_Response(403)]))
    with pytest.raises(RuntimeError, match="SEC_USER_AGENT"):
        client.get_json("u")


def test_table_contracts():
    assert SecFundamentals.table.qualified == "fundamentals.sec_facts"
    assert SecFilings.table.qualified == "fundamentals.sec_filings"
    assert "accession" in SecFundamentals.table.primary_key
    assert ("us-gaap", "LongTermDebt") in CONCEPTS
    assert len(set(CONCEPTS)) == len(CONCEPTS)


@pytest.mark.network
@pytest.mark.skipif(not os.getenv("SEC_USER_AGENT"), reason="SEC_USER_AGENT not set")
def test_live_edgar(monkeypatch):
    monkeypatch.setenv("SEC_TICKERS", "AAPL")
    frame = SecFundamentals().fetch(Window(start=date(2023, 1, 1), end=date.today()))
    assert isinstance(frame, pd.DataFrame) and (frame["concept"] == "Assets").any()


STAYS = pd.DataFrame(
    [
        ("FB", date(2013, 12, 23), date(2022, 6, 9), 1326801),
        ("META", date(2022, 6, 9), None, 1326801),
        ("DOW", date(1996, 1, 2), date(2017, 9, 1), 29915),  # Dow Chemical
        ("DOW", date(2019, 4, 1), None, 1751788),
        ("LEHMQ", date(1998, 1, 12), date(2008, 9, 17), 806085),  # gone before XBRL
        ("SNDK", date(2006, 4, 20), date(2016, 5, 13), 1000180),
        ("XYZ", date(2010, 1, 4), date(2016, 5, 13), None),
        ("GONE", date(2012, 1, 3), date(2026, 3, 2), 77),
    ],
    columns=["ticker", "date_added", "date_removed", "cik"],
)


def test_past_companies_are_there_and_a_ticker_names_one_company_only():
    companies = sec.past_companies({1326801: "META", 1751788: "DOW"}, STAYS)
    assert companies == {1326801: "FB META", 1751788: "DOW", 29915: "", 1000180: "SNDK", 77: "GONE"}


@pytest.fixture
def fake_universe(monkeypatch):
    asked = []

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def get_json(self, url):
            asked.append(int(url.rsplit("CIK", 1)[1].split(".")[0]))
            return {**FACTS, "cik": asked[-1]}

    monkeypatch.delenv("SEC_TICKERS", raising=False)
    monkeypatch.setattr(sec_fundamentals, "SecClient", FakeClient)
    monkeypatch.setattr(sec_fundamentals, "resolve_ciks", lambda client, tickers: {1326801: "META", 1751788: "DOW"})
    monkeypatch.setattr(sec_fundamentals.sp500_membership, "load", lambda: STAYS.drop(columns="cik"))
    monkeypatch.setattr(sec_fundamentals, "load_ciks", lambda: STAYS[["ticker", "date_added", "cik"]])
    return asked


def test_a_full_run_fetches_the_past_members_in_parts(fake_universe, monkeypatch):
    monkeypatch.setattr(sec_fundamentals, "COMPANIES_PER_FRAME", 2)
    source = SecFundamentals()
    frames = list(source.frames(None, Window.everything()))
    assert [f["cik"].nunique() for f in frames] == [2, 2, 1]
    assert sorted(fake_universe) == [77, 29915, 1000180, 1326801, 1751788]


def test_a_routine_run_leaves_the_past_members_without_history_to_a_full_one(fake_universe, caplog):
    caplog.set_level("INFO")
    window = Window(start=date(2026, 11, 27), end=date(2026, 12, 27))
    SecFundamentals().fetch(window, with_history={1326801, 1751788, 1000180})
    assert sorted(fake_universe) == [1326801, 1751788]
    assert "2 past members have no facts stored" in caplog.text
    # One that left in the last two years is read on, once its history is there.
    fake_universe.clear()
    SecFundamentals().fetch(window, with_history={1326801, 1751788, 1000180, 77})
    assert sorted(fake_universe) == [77, 1326801, 1751788]
