"""sp500-delistings: the Form 25 parser on a recorded 25-NSE, the
classification of ended stays on synthetic filings, and the source's
contract with a fake EDGAR."""

from datetime import date

import pandas as pd
import pytest

from data_ingest.core.source import Window
from data_ingest.core.spec import WriteMode
from data_ingest.sources import sp500_delistings as sd
from data_ingest.sources.sp500_delistings import (
    Sp500Delistings,
    classify,
    filings_of,
    is_common,
    parse_form25,
    symbol_changes,
)

# Twitter's 25-NSE, filed by the NYSE on 2022-10-28 (accession
# 0000876661-22-000890), as EDGAR serves it, address left out.
TWITTER_25NSE = """<?xml version="1.0"?>
<notificationOfRemoval>
    <schemaVersion>X0203</schemaVersion>
    <exchange>
        <cik>0000876661</cik>
        <entityName>NEW YORK STOCK EXCHANGE LLC</entityName>
    </exchange>
    <issuer>
        <cik>0001418091</cik>
        <entityName>TWITTER, INC.</entityName>
        <fileNumber>001-36164</fileNumber>
    </issuer>
    <descriptionClassSecurity>Common Stock</descriptionClassSecurity>
    <ruleProvision>17 CFR 240.12d2-2(a)(3)</ruleProvision>
    <signatureData>
        <signatureDate>2022-10-28</signatureDate>
    </signatureData>
</notificationOfRemoval>
"""

# The shape of a submissions page: parallel arrays, newest first.
PAGE = {
    "form": ["15-12G", "25-NSE", "10-Q", "25-NSE"],
    "filingDate": ["2022-11-07", "2022-10-28", "2022-07-29", "2019-05-02"],
    "accessionNumber": ["0001193125-22-279042", "0000876661-22-000890", "0001418091-22-000123", "0000876661-19-000111"],
    "primaryDocument": ["d412732d1512g.htm", "xslF25X02/primary_doc.xml", "twtr-20220630.htm", "xslF25X02/primary_doc.xml"],
}


def stay(ticker="TWTR", added=date(2018, 6, 7), removed=date(2022, 11, 8)):
    return {"ticker": ticker, "date_added": added, "date_removed": removed, "cik_source": "wikipedia"}


def test_form25_gives_exchange_class_and_reason():
    assert parse_form25(TWITTER_25NSE) == {
        "exchange": "NEW YORK STOCK EXCHANGE LLC",
        "security": "Common Stock",
        "rule": "12d2-2(a)(3)",
        "reason": "substituted",
    }


@pytest.mark.parametrize("provision, rule, reason", [
    ("17 CFR 240.12d2-2(a)(1)", "12d2-2(a)(1)", "redeemed"),
    ("17 CFR 240.12d2-2(a)(4)", "12d2-2(a)(4)", "extinguished"),
    ("17 CFR 240.12d2-2(b)", "12d2-2(b)", "exchange"),
    ("17 CFR 240.12d2-2(c)", "12d2-2(c)", "issuer"),
    ("", None, None),
])
def test_each_rule_has_its_reason(provision, rule, reason):
    parsed = parse_form25(TWITTER_25NSE.replace("17 CFR 240.12d2-2(a)(3)", provision))
    assert (parsed["rule"], parsed["reason"]) == (rule, reason)


def test_a_document_that_is_not_xml_gives_nothing():
    assert parse_form25("<html>not a form</html")["reason"] is None


def test_which_classes_are_the_common_stock():
    assert is_common("Common Stock") and is_common("Class A Common Stock, par value $0.01") and is_common(None)
    assert not is_common("5.375% Notes due 2026")
    assert not is_common("Depositary Shares, each representing 1/1000th of a share of Series A Preferred Stock")
    assert not is_common("Warrants")
    assert is_common("Common stock and preferred stock")  # SVB's, struck off by Nasdaq in 2023
    assert is_common("Ordinary Shares") and is_common("Capital Stock")
    assert not is_common("LUNARS linked to the S&P 500 Index, maturing September 5, 2006")


def test_filings_of_keeps_forms_25_and_15_and_points_at_the_raw_xml():
    filings = filings_of([PAGE], 1418091)
    assert [f["form"] for f in filings] == ["25-NSE", "25-NSE", "15-12G"]
    assert filings[1]["document"] == "primary_doc.xml"
    assert sd.document_url(filings[1]) == (
        "https://www.sec.gov/Archives/edgar/data/1418091/000087666122000890/primary_doc.xml")


def test_a_merger_is_delisted_with_its_reason():
    filings = filings_of([PAGE], 1418091)
    row = classify(stay(), 1418091, filings, {"0000876661-22-000890": parse_form25(TWITTER_25NSE)}, False, False)
    assert row["status"] == "delisted"
    assert row["filed"] == date(2022, 10, 28) and row["reason"] == "substituted"
    assert row["exchange"] == "NEW YORK STOCK EXCHANGE LLC"


def test_a_form25_outside_the_window_is_not_read():
    filings = filings_of([PAGE], 1418091)
    row = classify(stay(removed=date(2024, 1, 2)), 1418091, filings, {}, False, False)
    assert row["status"] == "not_found"
    row = classify(stay(removed=date(2019, 6, 1)), 1418091, filings, {}, False, False)
    assert row["status"] == "delisted" and row["filed"] == date(2019, 5, 2)


def test_a_form25_on_another_class_is_not_the_delisting():
    filings = filings_of([PAGE], 1418091)
    notes = parse_form25(TWITTER_25NSE.replace("Common Stock", "3.875% Notes due 2027"))
    row = classify(stay(), 1418091, filings, {"0000876661-22-000890": notes}, False, False)
    assert row["status"] == "deregistered" and row["form"] == "15-12G"


def test_without_form25_a_form15_is_a_deregistration():
    page = {k: v[:1] for k, v in PAGE.items()}
    row = classify(stay(), 1418091, filings_of([page], 1418091), {}, False, True)
    assert row["status"] == "deregistered" and row["filed"] == date(2022, 11, 7)


def test_the_other_statuses():
    assert classify(stay(), None, [], {}, False, False)["status"] == "no_cik"
    assert classify(stay(), 1, filings_of([PAGE], 1), {}, True, True)["status"] == "symbol_change"
    assert classify(stay(), 1, [], {}, False, True)["status"] == "still_trading"
    assert classify(stay(), 1, [], {}, False, False)["status"] == "not_found"


def test_a_symbol_change_is_the_same_cik_opening_a_stay_the_day_one_ends():
    stays = pd.DataFrame([
        {"ticker": "FB", "date_added": date(2013, 12, 23), "date_removed": date(2022, 6, 9), "cik": 1326801},
        {"ticker": "META", "date_added": date(2022, 6, 9), "date_removed": None, "cik": 1326801},
        {"ticker": "XYZ", "date_added": date(2001, 1, 2), "date_removed": date(2022, 6, 9), "cik": 99},
    ])
    assert symbol_changes(stays) == {("FB", date(2013, 12, 23))}


class FakeClient:
    """EDGAR as the source sees it: one company with an older page."""

    def __init__(self, *args, **kwargs):
        self.urls = []

    def ticker_to_cik(self):
        return {"AAPL": 320193}

    def get_json(self, url):
        self.urls.append(url)
        if url.endswith("CIK0001418091.json"):
            return {"cik": "1418091", "filings": {
                "recent": {k: v[:3] for k, v in PAGE.items()},
                "files": [
                    {"name": "CIK0001418091-submissions-001.json", "filingFrom": "2013-01-01", "filingTo": "2019-12-31"},
                    {"name": "CIK0001418091-submissions-002.json", "filingFrom": "2000-01-01", "filingTo": "2012-12-31"},
                ]}}
        if url.endswith("submissions-001.json"):
            return {k: v[3:] for k, v in PAGE.items()}
        return None

    def get_text(self, url):
        self.urls.append(url)
        return TWITTER_25NSE


def test_source_contract(mocker):
    membership = pd.DataFrame([
        {"ticker": "TWTR", "date_added": date(2018, 6, 7), "date_removed": date(2022, 11, 8), "as_of": date(2026, 10, 11)},
        {"ticker": "OLD", "date_added": date(1996, 1, 2), "date_removed": date(1998, 3, 2), "as_of": date(2026, 10, 11)},
        {"ticker": "AAPL", "date_added": date(1996, 1, 2), "date_removed": None, "as_of": date(2026, 10, 11)},
    ])
    ciks = pd.DataFrame([
        {"ticker": "TWTR", "date_added": date(2018, 6, 7), "cik": 1418091, "cik_source": "wikipedia"},
        {"ticker": "OLD", "date_added": date(1996, 1, 2), "cik": pd.NA, "cik_source": "unresolved"},
    ])
    ciks["cik"] = ciks["cik"].astype("Int64")
    mocker.patch.object(sd.sp500_membership, "load", return_value=membership)
    mocker.patch.object(sd, "load_ciks", return_value=ciks)
    client = FakeClient()
    mocker.patch.object(sd, "SecClient", return_value=client)

    source = Sp500Delistings()
    frame = source.fetch(Window.everything())
    assert source.write_mode is WriteMode.UPSERT
    assert list(frame.columns) == source.table.column_names
    assert not frame.duplicated(list(source.table.primary_key)).any()
    rows = frame.set_index("ticker")
    assert rows.loc["TWTR", "status"] == "delisted" and rows.loc["TWTR", "reason"] == "substituted"
    assert rows.loc["OLD", "status"] == "no_cik"
    assert "AAPL" not in rows.index  # a stay that has not ended
    # Only the older page that overlaps the window is read.
    assert not any(url.endswith("submissions-002.json") for url in client.urls)

    recent = source.fetch(Window(start=date(2020, 1, 1), end=date(2026, 12, 15)))
    assert list(recent["ticker"]) == ["TWTR"]


def test_a_company_still_reporting_after_its_exit_was_still_trading():
    assert sd.last_report([PAGE]) == date(2022, 7, 29)
    removed = stay(removed=date(2021, 1, 4))
    assert classify(removed, 1, [], {}, False, False, date(2022, 7, 29))["status"] == "still_trading"
    assert classify(removed, 1, [], {}, False, False, date(2021, 2, 1))["status"] == "not_found"


def test_every_stay_of_the_membership_file_has_its_cik_row():
    """scripts/refresh_sp500_ciks.py must be run after
    refresh_sp500_membership.py: a stay missing here falls back to EDGAR's
    ticker map of the day, which forgets a symbol soon after a merger."""
    import pandas as pd
    from data_ingest.sources._constituents import SP500_MEMBERSHIP_FILE

    stays = pd.read_csv(SP500_MEMBERSHIP_FILE, dtype=str, keep_default_na=False)
    ciks = pd.read_csv(SP500_MEMBERSHIP_FILE.parent / "sp500_ciks.csv", dtype=str, keep_default_na=False)
    missing = set(zip(stays["ticker"], stays["date_added"])) - set(zip(ciks["ticker"], ciks["date_added"]))
    assert not missing, f"run scripts/refresh_sp500_ciks.py: no CIK row for {sorted(missing)[:10]}"
