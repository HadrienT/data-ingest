"""sp500-delistings: the Form 25 parsers on recorded forms, what tells a
delisting from a move and from a reorganisation, the classification of ended
stays on synthetic filings, and the source's contract with a fake EDGAR."""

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
    moves_listing,
    names_on,
    parse_form25,
    parse_issuer_form25,
    succeeds,
    succession_notices,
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


def test_a_class_that_only_names_the_common_stock_is_not_it():
    # What stood for Golden West's and Navistar's delistings until #68.
    assert not is_common("9.75% Trigger CAPITALS Linked to the Common Stock of Sunoco, Inc., maturing November 1, 2006")
    assert not is_common("Convertible Junior Preference Stock, Series D")
    assert is_common("Common Stock and Rights to Purchase Preference Stock")


def test_a_right_to_buy_the_common_stock_is_not_it():
    # IAC's 25-NSE of 2009-02-04 (accession 0001354457-09-000024): its warrants; the stock went on trading (#101).
    assert not is_common("Warrants to purchase 0.568454 of a share of IAC common stock at an exercise price of $19.49 per warrant, "
                         "Warrant to purchase 1.102090 shares of IAC common stock at an exercise price of $14.44 per warrant")
    assert not is_common("Units, each consisting of one share of Common Stock")
    assert is_common("Common Stock and Preferred Share Purchase Rights")
    assert is_common("Common Stock & Associated Purchase Rights")
    assert is_common("Warrants to purchase Common Stock; Common Stock, par value $0.01")


# The Form 25 Xerox filed on 2021-09-20 (accession 0001193125-21-277350), its
# text cut after the rule.
XEROX_25 = """<p>Commission File Number: 001-39013</p><p>Xerox Holdings Corporation</p><p>New York Stock Exchange</p>
<p>(Exact name of Issuer as specified in its charter, and name of Exchange where security is listed and/or registered)</p>
<p>201 Merritt 7, Norwalk, CT 06851 (203) 849-5216</p>
<p>(Address, including zip code, and telephone number, including area code, of Issuer&#8217;s principal executive offices)</p>
<p>Common Stock, $1 par value</p><p>(Description of class of securities)</p>
<p>&#9744; 17 CFR 240.12d2-2(a)(1)</p><p>&#9744; 17 CFR 240.12d2-2(a)(2)</p><p>&#9744; 17 CFR 240.12d2-2(a)(3)</p>
<p>&#9744; 17 CFR 240.12d2-2(a)(4)</p>
<p>&#9744; Pursuant to 17 CFR 240.12d2-2(b), the Exchange has complied with its rules to strike the class.<sup>1</sup></p>
<p>&#9746; Pursuant to 17 CFR 240.12d2-2(c), the Issuer has complied with the rules of the Exchange.</p>"""


def test_the_issuers_own_form25_gives_the_same():
    assert parse_issuer_form25(XEROX_25) == {
        "exchange": "New York Stock Exchange", "security": "Common Stock, $1 par value",
        "rule": "12d2-2(c)", "reason": "issuer"}
    # The box is an x in Wingdings, a checked box or typed, by the year.
    for ticked, empty in (("x", "&#168;"), ("&#254;", "o"), ("[X]", "[ ]")):
        form = XEROX_25.replace("&#9746;", ticked).replace("&#9744;", empty)
        assert parse_issuer_form25(form)["rule"] == "12d2-2(c)", ticked
    # Nothing on paper: "This document was generated as part of a paper submission."
    assert set(parse_issuer_form25("generated as part of a paper submission").values()) == {None}


def issuer_form25(filed=date(2021, 9, 20)):
    return {"cik": 1770450, "form": "25", "filed": filed, "accession": "0001193125-21-277350", "document": "d25.htm"}


def test_a_move_to_another_exchange_is_not_a_delisting():
    """Xerox left the index in March 2021 and the NYSE for Nasdaq in
    September, the same day it filed both forms."""
    filing, details = issuer_form25(), parse_issuer_form25(XEROX_25)
    xerox = stay("XRX", date(1996, 1, 2), date(2021, 3, 22))
    row = classify(xerox, 1770450, [filing], {filing["accession"]: details}, False, False, date(2026, 11, 5),
                   listed=[date(2021, 9, 20)])
    assert row["status"] == "still_trading"
    assert (row["form"], row["filed"], row["reason"]) == ("25", date(2021, 9, 20), "issuer")
    # A second listing given up, the first one kept: R.R. Donnelley in Chicago.
    chicago = {**details, "exchange": "Chicago Stock Exchange"}
    assert moves_listing(filing, chicago, date(2026, 11, 5), [])


def test_a_withdrawal_that_ends_the_listing_is_a_delisting():
    filing, details = issuer_form25(), parse_issuer_form25(XEROX_25)
    # No other exchange (going private), or no report after it (King
    # Pharmaceuticals, bought by Pfizer).
    assert not moves_listing(filing, details, date(2026, 11, 5), [])
    assert not moves_listing(filing, details, date(2021, 8, 1), [date(2021, 9, 20)])
    # An exchange's removal after a merger is never a move.
    assert not moves_listing(filing, {**details, "reason": "substituted"}, date(2026, 11, 5), [date(2021, 9, 20)])


def test_a_delisting_after_a_move_is_still_found():
    move, details = issuer_form25(), parse_issuer_form25(XEROX_25)
    end = {"cik": 1, "form": "25-NSE", "filed": date(2021, 12, 1), "accession": "end", "document": "primary_doc.xml"}
    row = classify(stay("XRX", removed=date(2021, 3, 22)), 1, [move, end],
                   {move["accession"]: details, "end": parse_form25(TWITTER_25NSE)}, False, False, date(2022, 3, 1),
                   listed=[date(2021, 9, 20)])
    assert row["status"] == "delisted" and row["filed"] == date(2021, 12, 1)


# From HF Sinclair's 8-K12B of 2022-03-14 (accession 0001193125-22-074381).
HF_SINCLAIR = """HF Sinclair replaced HollyFrontier as the public company trading on the New York Stock Exchange
under the symbol &#147;DINO.&#148; This Current Report is being filed for the purpose of establishing HF Sinclair as the
successor issuer to HollyFrontier pursuant to Rule 12g-3(a) under the Securities Exchange Act of 1934. Pursuant to Rule
12g-3(a) under the Exchange Act, shares of HF Sinclair common stock, par value $.01 per share (&#147;HF Sinclair Common
Stock&#148;), are deemed registered under Section 12(b) of the Exchange Act.</DOCUMENT><DOCUMENT>exhibits"""


def test_a_notice_of_succession_names_the_company_it_replaces():
    assert succeeds("HF Sinclair Corp", HF_SINCLAIR, ["HollyFrontier Corp"])
    assert not succeeds("HF Sinclair Corp", HF_SINCLAIR, ["Twitter, Inc."])
    # Three letters prove nothing: CA, Inc. was bought the week PennyMac, of
    # Westlake Village, CA, reorganised.
    assert not succeeds("PennyMac Financial Services, Inc.", HF_SINCLAIR + " CA 91361", ["CA, INC."])


def test_a_merger_of_two_companies_is_not_a_reorganisation():
    """Rule 12g-3(c): Eaton as the successor to Eaton and to Cooper."""
    eaton = ("Pursuant to Rule 12g-3(c) under the Exchange Act, New Eaton is the successor issuer to Eaton and to Cooper. New "
             "Eaton's Ordinary Shares are deemed to be registered under Section 12(b) of the Exchange Act.")
    assert not succeeds("Eaton Corp plc", eaton, ["Cooper Industries plc"])


def test_a_consolidation_of_classes_registered_differently_is_a_merger_too():
    """Rule 12g-3(d): NYSE Euronext and ICE into ICE Group."""
    ice = ("trading in shares of NYSE Euronext common stock has been halted. Pursuant to Rule 12g-3(d) under the Exchange Act "
           "the ICE Group Shares are deemed to be registered under Section 12(b) of the Exchange Act.")
    assert not succeeds("IntercontinentalExchange Group, Inc.", ice, ["NYSE Euronext"])


def test_an_ordinary_word_is_not_a_company():
    """From Sohu's and Mednax's notices, taken for successions to Time Warner
    (bought by AT&T) and National City (by PNC) in the same weeks."""
    sohu = ("the common stock of Sohu Delaware, which were delisted as of the Effective Time. Sohu Cayman is the successor issuer "
            "of Sohu Delaware pursuant to Rule 12g-3. The Ordinary Shares are deemed registered under Section 12(b).")
    assert not succeeds("Sohu.com Ltd", sohu, ["TIME WARNER INC."])
    assert succeeds("Sohu.com Ltd", sohu, ["SOHU COM INC"])
    assert not succeeds("MEDNAX, INC.", "National Medical. " + sohu, ["NATIONAL CITY CORP"])
    # A lender named beside the rule: Wachovia Bank, the week it was bought.
    assert not succeeds("MEDNAX, INC.", sohu + " Wachovia Bank, National Association, as Agent", ["WACHOVIA CORP NEW"])


def test_a_short_name_after_the_full_one_is_enough():
    """Paramount Skydance's notice gives the full name once, far from the rule."""
    text = ("Paramount Global merged. " + "x " * 600 + "Paramount Skydance is the successor issuer to Paramount pursuant to Rule "
            "12g-3(a). Shares of Class B Common Stock are deemed to be registered under Section 12(b).")
    assert succeeds("Paramount Skydance Corp", text, ["Paramount Global"])


def test_taking_over_the_notes_is_not_taking_over_the_shares():
    """Wisconsin Energy's subsidiary for the notes of Integrys, whose
    shareholders were bought out."""
    integrys = ("the Company as the successor issuer to Integrys pursuant to Rule 12g-3. Pursuant to Rule 12g-3(a) under the "
                "Exchange Act, the 6.00% Junior Subordinated Notes due 2073 of the Company are deemed registered.")
    assert not succeeds("INTEGRYS HOLDING, INC.", integrys, ["INTEGRYS ENERGY GROUP, INC."])


def test_the_notices_of_a_quarter():
    index = ("Form Type   Company Name   CIK   Date Filed  File Name\n"
             "8-K              OTHER CORP      1   2022-03-14  edgar/data/1/0000000001-22-000001.txt         \n"
             "8-K12B           HF Sinclair Corp           1915657     2022-03-14  edgar/data/1915657/0001193125-22-074381.txt\n"
             "8-K12B/A         HF Sinclair Corp           1915657     2022-03-20  edgar/data/1915657/0001193125-22-080000.txt\n")
    assert succession_notices(index) == [{
        "form": "8-K12B", "name": "HF Sinclair Corp", "cik": 1915657, "filed": date(2022, 3, 14),
        "accession": "0001193125-22-074381"}]


def test_the_names_of_a_company_at_a_date():
    company = {"name": "Broadridge New", "formerNames": [
        {"name": "Old Name", "from": "1996-01-02T00:00:00.000Z", "to": "2005-05-01T00:00:00.000Z"},
        {"name": "Middle Name", "from": "2005-05-01T00:00:00.000Z", "to": "2015-05-01T00:00:00.000Z"}]}
    assert names_on(company, date(2010, 1, 4)) == ["Middle Name", "Broadridge New"]


def test_a_reorganised_company_points_at_its_successor():
    filing = {"cik": 48039, "form": "25-NSE", "filed": date(2022, 3, 15), "accession": "old", "document": "primary_doc.xml"}
    notice = {"form": "8-K12B", "name": "HF Sinclair Corp", "cik": 1915657, "filed": date(2022, 3, 14),
              "accession": "0001193125-22-074381"}
    row = classify(stay("HFC", removed=date(2021, 6, 4)), 48039, [filing], {"old": parse_form25(TWITTER_25NSE)}, False, False,
                   successions={"old": notice})
    assert row["status"] == "reorganised" and row["cik"] == 48039
    assert (row["form"], row["reason"], row["filed"]) == ("8-K12B", "succession", date(2022, 3, 14))
    assert row["url"] == "https://www.sec.gov/Archives/edgar/data/1915657/0001193125-22-074381.txt"


def test_a_bank_that_failed_is_delisted_without_a_cik():
    row = classify(stay("SBNY", date(2021, 12, 20), date(2023, 3, 15)), None, [], {}, False, False)
    assert (row["status"], row["reason"], row["filed"]) == ("delisted", "bank_failure", date(2023, 3, 12))
    assert row["cik"] is None and "57053" in row["url"]
    # The same symbol at another time is not the bank.
    assert classify(stay("FRC", date(1996, 1, 2), date(2001, 3, 15)), None, [], {}, False, False)["status"] == "no_cik"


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


INDEX = "8-K12B           X Holdings Corp       1     2022-10-27  edgar/data/1/0000000001-22-000001.txt\n"


class FakeClient:
    """EDGAR as the source sees it: one company with an older page, and one
    notice of succession in the quarter it was delisted."""

    notice = "X Holdings Corp is the successor issuer to Other Co pursuant to Rule 12g-3(a)"

    def __init__(self, *args, **kwargs):
        self.urls = []

    def ticker_to_cik(self):
        return {"AAPL": 320193}

    def get_json(self, url):
        self.urls.append(url)
        if url.endswith("CIK0001418091.json"):
            return {"cik": "1418091", "name": "TWITTER, INC.", "formerNames": [], "filings": {
                "recent": {k: v[:3] for k, v in PAGE.items()},
                "files": [
                    {"name": "CIK0001418091-submissions-001.json", "filingFrom": "2013-01-01", "filingTo": "2019-12-31"},
                    {"name": "CIK0001418091-submissions-002.json", "filingFrom": "2000-01-01", "filingTo": "2012-12-31"},
                ]}}
        if url.endswith("submissions-001.json"):
            return {k: v[3:] for k, v in PAGE.items()}
        return None

    def get_text(self, url, first_bytes=None):
        self.urls.append(url)
        if url.endswith("form.idx"):
            return INDEX if "2022/QTR4" in url else None
        if url.endswith(".txt"):
            return self.notice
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


def test_the_source_finds_the_successor(mocker):
    membership = pd.DataFrame([
        {"ticker": "TWTR", "date_added": date(2018, 6, 7), "date_removed": date(2022, 11, 8), "as_of": date(2026, 10, 11)}])
    ciks = pd.DataFrame([{"ticker": "TWTR", "date_added": date(2018, 6, 7), "cik": 1418091, "cik_source": "wikipedia"}])
    mocker.patch.object(sd.sp500_membership, "load", return_value=membership)
    mocker.patch.object(sd, "load_ciks", return_value=ciks)
    client = FakeClient()
    client.notice = HF_SINCLAIR.replace("HollyFrontier", "Twitter")
    mocker.patch.object(sd, "SecClient", return_value=client)
    row = Sp500Delistings().fetch(Window.everything()).iloc[0]
    assert row["status"] == "reorganised" and row["url"].endswith("/data/1/0000000001-22-000001.txt")


def test_a_succession_that_was_a_step_of_a_takeover_is_not_found():
    """Albertsons in 2006, read by hand."""
    client = FakeClient()
    client.notice = HF_SINCLAIR
    found = sd._Successions(client).of(["HollyFrontier Corp"], date(2022, 10, 28))
    assert found["accession"] == "0000000001-22-000001"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sd, "TAKEOVER_STEPS", {"0000000001-22-000001"})
        assert sd._Successions(client).of(["HollyFrontier Corp"], date(2022, 10, 28)) is None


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
