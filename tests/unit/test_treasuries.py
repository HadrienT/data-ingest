"""TreasuryDirect's price files and auctions: what a zero is, the first months
without terms, days without a file, answers that are not one. The prices are
invented; the shape of the files is the site's in December 2026."""

from datetime import date

import pytest

from data_ingest.cli import schedule_label
from data_ingest.core.source import Window
from data_ingest.registry import dag_units, get_source
from data_ingest.sources import _treasurydirect, treasury_auctions, treasury_prices
from data_ingest.sources._treasurydirect import FedInvest, parse_auctions, parse_prices
from data_ingest.sources.treasury_auctions import TreasuryAuctions
from data_ingest.sources.treasury_prices import FIRST_DAY, TreasuryPrices

FRIDAY = date(2026, 12, 18)
CSV = (
    "912797AA1,MARKET BASED BILL,0.0,12/22/2026,,0.000000,99.950000,99.980000\n"
    "91282CAA2,MARKET BASED NOTE,0.0425,12/31/2028,,100.500000,100.437500,100.406250\n"
    "912810AA3,TIPS,0.02125,02/15/2041,,98.500000,98.250000,98.375000\n"
    "91282CAA4,MARKET BASED FRN,0.044254337399999996,10/31/2028,,99.973121,99.966356,99.966356\n"
)
BEFORE_TERMS = "91282CAA2,,0.0,,,100.500000,100.437500,100.406250\n"


class Answer:
    def __init__(self, text, content_type="application/csv;charset=ISO-8859-1"):
        self.text = text
        self.headers = {"content-type": content_type}

    def raise_for_status(self):
        pass


class Site:
    """The form: `files` maps a day to its CSV, any other day is empty."""

    def __init__(self, files, content_type="application/csv"):
        self.files, self.content_type = files, content_type
        self.opened, self.asked = 0, []

    def get(self, url, timeout):
        self.opened += 1
        return Answer('<input type="hidden" name="_csrf" value="tok-1" />', "text/html")

    def post(self, url, timeout, data):
        assert data["_csrf"] == "tok-1" and data["fileType"] == "csv"
        day = date(int(data["priceDateYear"]), int(data["priceDateMonth"]), int(data["priceDateDay"]))
        self.asked.append(day)
        return Answer(self.files.get(day, ""), self.content_type)


def client(site, pauses=None):
    return FedInvest(session=site, sleep=(pauses if pauses is not None else []).append)


def test_the_rows_of_a_day():
    rows = {r["cusip"]: r for r in parse_prices(CSV, FRIDAY)}
    assert [r["security_type"] for r in rows.values()] == ["BILL", "NOTE", "TIPS", "FRN"]
    assert rows["91282CAA2"] == {
        "date": FRIDAY, "cusip": "91282CAA2", "security_type": "NOTE", "coupon": 4.25, "maturity": date(2028, 12, 31),
        "call_date": None, "buy": 100.5, "sell": 100.4375, "end_of_day": 100.40625,
    }
    assert list(rows["91282CAA2"]) == TreasuryPrices.table.column_names


def test_a_price_of_zero_is_no_price():
    assert parse_prices(CSV, FRIDAY)[0]["buy"] is None
    not_yet = CSV.replace("100.406250", "0.000000")
    assert parse_prices(not_yet, FRIDAY)[1]["end_of_day"] is None


def test_the_first_months_have_no_terms_and_no_coupon_is_made_up():
    (row,) = parse_prices(BEFORE_TERMS, date(2008, 6, 2))
    assert row["security_type"] is row["coupon"] is row["maturity"] is None
    assert row["sell"] == 100.4375


def test_a_callable_bond_keeps_its_call_date():
    (row,) = parse_prices("912810AA5,MARKET BASED BOND,0.1175,11/15/2014,11/15/2009,111.5,111.25,111.375\n",
                          date(2008, 10, 15))
    assert (row["maturity"], row["call_date"], row["coupon"]) == (date(2014, 11, 15), date(2009, 11, 15), 11.75)


@pytest.mark.parametrize("line", [
    "91282CAA2,MARKET BASED NOTE,0.0425,12/31/2028,,100.5,100.4\n",            # a field short
    "91282CAA2,MARKET BASED NOTE,0.0425,12/31/2025,,100.5,100.4,100.4\n",      # matured
    "91282CAA2,MARKET BASED NOTE,0.0425,12/31/2028,,100.5,n/a,100.4\n",        # not a number
    "91282CAA2,MARKET BASED NOTE,0.0425,12/31/2028,,100.5,-1.0,100.4\n",
    "CUSIP,SECURITY TYPE,RATE,MATURITY DATE,CALL DATE,BUY,SELL,END OF DAY\n",  # a header appears
    "91282CAA2,MARKET BASED NOTE,0.0425,12/31/2028,,100.5,100.4,100.4\n" * 2,  # twice the same
])
def test_an_unexpected_line_stops_the_day_and_names_it(line):
    with pytest.raises(ValueError, match="2026-12-18, line"):
        parse_prices(line, FRIDAY)


def test_a_window_asks_the_weekdays_once_each_with_one_token_and_a_pause():
    site, pauses = Site({FRIDAY: CSV, date(2026, 12, 21): CSV.replace("100.5", "100.6")}), []
    frames = list(TreasuryPrices().days(Window(start=FRIDAY, end=date(2026, 12, 22)), client(site, pauses)))
    assert [f["date"].iloc[0] for f in frames] == [FRIDAY, date(2026, 12, 21)]
    assert site.asked == [FRIDAY, date(2026, 12, 21), date(2026, 12, 22)]
    assert site.opened == 1 and pauses == [2.0] * 3


def test_nothing_is_asked_before_the_first_file(monkeypatch):
    site = Site({FIRST_DAY: BEFORE_TERMS})
    frames = TreasuryPrices().days(Window(start=date(2008, 1, 1), end=date(2008, 6, 2)), client(site))
    assert len(list(frames)) == 1
    assert site.asked[0] == FIRST_DAY


def test_a_week_without_a_file_is_an_error():
    with pytest.raises(ValueError, match="5 weekdays without a file"):
        list(TreasuryPrices().days(Window(start=date(2026, 12, 7), end=date(2026, 12, 18)), client(Site({}))))


def test_a_page_instead_of_the_file_is_an_error():
    site = Site({FRIDAY: "<html>"}, content_type="text/html")
    with pytest.raises(ValueError, match="did not come back as a CSV"):
        client(site).day(FRIDAY)
    assert len(site.asked) == 3


def test_an_expired_session_is_opened_again():
    site, pauses = Site({FRIDAY: CSV}), []
    answer = site.post

    def expired_once(url, timeout, data):
        site.post = answer
        return Answer("<html>", "text/html")

    site.post = expired_once
    assert client(site, pauses).day(FRIDAY) == CSV
    assert site.opened == 2 and pauses == [2.0, 10.0, 2.0]


def test_the_same_file_for_two_days_is_an_error():
    asked = client(Site({FRIDAY: CSV, date(2026, 12, 21): CSV}))
    asked.day(FRIDAY)
    with pytest.raises(ValueError, match="2026-12-21 has the very file of 2026-12-18"):
        asked.day(date(2026, 12, 21))


def record(**changes):
    return {
        "cusip": "91282CGH8", "issueDate": "2026-02-02T00:00:00", "type": "Note", "securityTerm": "2-Year",
        "originalSecurityTerm": "5-Year", "reopening": "Yes", "competitiveAuctionCloseDate": "2026-01-26T00:00:00",
        "datedDate": "2026-01-31T00:00:00", "maturityDate": "2028-01-31T00:00:00", "eligibleToCallDate": "",
        "interestRate": "3.500", "highYield": "3.580", "highPrice": "99.846", **changes,
    }


def test_an_auction_keeps_what_was_sold_and_what_it_was_at_first():
    (row,) = parse_auctions([record()])
    assert (row["term"], row["original_term"], row["reopening"]) == ("2-Year", "5-Year", True)
    assert (row["issue_date"], row["auction_date"]) == (date(2026, 2, 2), date(2026, 1, 26))
    assert (row["coupon"], row["high_yield"], row["high_price"], row["call_date"]) == (3.5, 3.58, 99.846, None)
    assert list(row) == TreasuryAuctions.table.column_names


def test_an_announced_auction_has_no_yield_yet():
    (row,) = parse_auctions([record(interestRate="", highYield="", highPrice="")])
    assert row["coupon"] is row["high_yield"] is row["high_price"] is None


def test_every_kind_of_auction_or_none(monkeypatch):
    monkeypatch.setattr(treasury_auctions.time, "sleep", lambda s: None)
    monkeypatch.setattr(treasury_auctions, "auctions", lambda kind: [record(cusip=f"9128{kind:_>5}", type=kind)])
    frame = TreasuryAuctions().fetch(Window.everything())
    assert frame["security_type"].tolist() == ["NOTE", "BOND", "TIPS", "FRN"]
    monkeypatch.setattr(treasury_auctions, "auctions", lambda kind: [] if kind == "TIPS" else [record()])
    with pytest.raises(ValueError, match="no TIPS"):
        TreasuryAuctions().fetch(Window.everything())


@pytest.mark.parametrize("name", ["treasury-prices", "treasury-auctions"])
def test_neither_source_runs_by_itself(name):
    # No schedule and no inputs: no Airflow DAG, and `ingest run --all` leaves it out.
    source = get_source(name)
    assert source.schedule is None and not source.inputs
    assert name not in {s.name for _, members in dag_units() for s in members}
    assert schedule_label(source) == "manual"


@pytest.mark.network
def test_the_site_still_answers():
    text = FedInvest().day(FRIDAY)
    rows = parse_prices(text, FRIDAY)
    assert len(rows) == 464
    assert {r["security_type"] for r in rows} == {"BILL", "NOTE", "BOND", "TIPS", "FRN"}
    assert parse_auctions(_treasurydirect.auctions("FRN"))
    assert treasury_prices.FIRST_DAY < FRIDAY
