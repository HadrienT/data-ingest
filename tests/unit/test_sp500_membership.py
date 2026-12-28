"""sp500-membership: the committed history is well-formed, and the universe
at a past date holds nobody who entered the index later."""

import importlib.util
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from data_ingest.core.source import Window
from data_ingest.sources._constituents import sp500_members, sp500_priced
from data_ingest.sources.sp500_delistings import load_ciks
from data_ingest.sources.sp500_prices import SP500Prices
from data_ingest.sources.sp500_membership import SP500Membership, load, members_on

HISTORY_START = date(1996, 1, 2)
SHARE_CLASSES = {("CMCSA", "CMCSK"), ("DISCA", "DISCK"), ("FON", "PCS"), ("FOX", "FOXA"), ("GOOG", "GOOGL"), ("NWS", "NWSA"), ("PCS", "S"), ("UA", "UAA")}

#: Two companies under one CIK, whose stays are right: the Merck of before
#: 2009-11 has the CIK of Schering-Plough, the registrant it became, and the
#: Unum of before 1999 that of Provident, for the same reason.
WRONG_CIK = {("MRK", "SGP"), ("PVT", "UNM")}


@pytest.fixture(scope="module")
def history():
    return load()


def test_every_stay_is_dated_and_ends_after_it_starts(history):
    assert history["date_added"].notna().all() and (history["date_added"] >= HISTORY_START).all()
    closed = history[history["date_removed"].notna()]
    assert (closed["date_removed"] > closed["date_added"]).all()
    assert not history.duplicated(["ticker", "date_added"]).any()


def test_the_stays_of_a_ticker_do_not_overlap(history):
    for _, stays in history.groupby("ticker"):
        stays = stays.sort_values("date_added")
        ends = stays["date_removed"].tolist()
        assert all(end is not None for end in ends[:-1])
        assert all(end <= start for end, start in zip(ends[:-1], stays["date_added"].tolist()[1:]))


@pytest.mark.parametrize("day", [date(1996, 1, 2), date(2000, 3, 10), date(2008, 9, 15), date(2015, 6, 30), date(2024, 1, 2)])
def test_the_index_has_about_five_hundred_members_at_any_date(history, day):
    assert 480 <= len(members_on(history, day)) <= 510


def test_the_index_had_five_hundred_companies_before_it_counted_share_classes(history):
    """487 of them in 1996 while a symbol two members had made them one (#96).
    The first second line of a company came in with Google's, in April 2014."""
    for day in pd.date_range("1996-01-02", "2014-03-01", freq="MS").date:
        assert 499 <= len(members_on(history, day)) <= 501, day


@pytest.mark.parametrize("ticker, inside, outside, cik", [
    ("TYC", date(2008, 1, 2), date(2010, 1, 4), 833444),  # out for seventeen months: it had moved to Switzerland
    ("TYC", date(2016, 9, 2), date(2016, 9, 6), 833444),
    ("ACE", date(2007, 3, 6), date(2009, 1, 2), 896159),
    ("ACE", date(2016, 1, 5), date(2016, 1, 15), 896159),
    ("WPI", date(2007, 3, 6), date(2013, 1, 24), 884629),
    ("ACT", date(2015, 6, 11), date(2015, 6, 15), 1578845),
])
def test_a_member_whose_symbol_was_later_shared_is_there_under_its_own(history, ticker, inside, outside, cik):
    assert ticker in members_on(history, inside) and ticker not in members_on(history, outside)
    ciks = load_ciks().set_index(["ticker", "date_added"])["cik"]
    stay = history[(history["ticker"] == ticker) & (history["date_added"] <= inside)].iloc[-1]
    assert ciks[ticker, stay["date_added"]] == cik


@pytest.mark.parametrize("ticker, before, after", [
    ("JCI", 53669, 833444), ("CB", 20171, 896159), ("AGN", 850693, 1578845), ("JPM", 68100, 19617), ("T", 5907, 732717)])
def test_a_shared_symbol_is_each_company_in_turn(history, ticker, before, after):
    ciks = load_ciks()
    assert ciks.loc[ciks["ticker"] == ticker, "cik"].tolist() == [before, after]


def test_every_stay_has_its_company_but_two_banks():
    ciks = load_ciks()
    assert set(ciks.loc[ciks["cik"].isna(), "ticker"]) == {"FRC", "SBNY"}  # they file with the FDIC


def test_nobody_is_in_the_universe_before_entering_the_index(history):
    """The acceptance criterion: for every stay and at several dates before
    it starts, the ticker is not a member unless an earlier stay says so."""
    for day in (date(2000, 1, 3), date(2005, 6, 1), date(2012, 12, 31), date(2020, 12, 18), date(2026, 1, 2)):
        members = members_on(history, day)
        entered_later = set(history.loc[history["date_added"] > day, "ticker"])
        earlier_stay = set(history.loc[history["date_added"] <= day, "ticker"])
        assert not (members & (entered_later - earlier_stay))


def test_known_entries_exits_and_changes_of_symbol(history):
    assert "TSLA" not in members_on(history, date(2020, 12, 18))
    assert "TSLA" in members_on(history, date(2020, 12, 21))
    # Facebook became META on 2022-06-09: the symbol of the time.
    assert "FB" in members_on(history, date(2020, 1, 2)) and "META" not in members_on(history, date(2020, 1, 2))
    assert "META" in members_on(history, date(2023, 1, 3)) and "FB" not in members_on(history, date(2023, 1, 3))
    # Lehman left the index in September 2008; the file knows it by the
    # symbol it took once delisted.
    assert "LEHMQ" in members_on(history, date(2008, 9, 1)) and "LEHMQ" not in members_on(history, date(2008, 10, 1))
    # A share class is written the way Yahoo writes it.
    assert "BRK-B" in members_on(history, date(2024, 1, 2))


def test_the_removal_day_is_the_first_day_out(history):
    stay = history[(history["ticker"] == "FB")].iloc[0]
    assert stay["ticker"] in members_on(history, date(2022, 6, 8))
    assert stay["date_removed"] == date(2022, 6, 9)
    assert "FB" not in members_on(history, stay["date_removed"])


def test_source_contract(history):
    source = SP500Membership()
    frame = source.fetch(Window.recent(0))
    assert list(frame.columns) == source.table.column_names
    assert len(frame) == len(history) > 1200
    assert frame["as_of"].nunique() == 1


def test_the_priced_universe_is_the_members_and_those_who_left_recently(history):
    today = date(2026, 10, 11)
    priced = set(sp500_priced(today))
    assert set(sp500_members()) <= priced
    # Molson Coors left on 2026-09-21: still priced. Lehman is long gone.
    assert "TAP" in priced and "TAP" not in sp500_members()
    assert "LEHMQ" not in priced
    # Two years on, it is dropped.
    assert "TAP" not in sp500_priced(date(2028, 10, 1))


def test_sp500_prices_follows_the_index_and_keeps_its_extras():
    tickers = SP500Prices().tickers()
    assert tickers == sorted(set(tickers))
    assert set(sp500_members()) <= set(tickers)
    assert {"^GSPC", "SPY", "CL=F", "BTC-USD"} <= set(tickers)


def test_no_company_has_two_stays_at_once_under_two_symbols(history):
    """Coca-Cola Enterprises was in the base file as CCE and as CCEP from
    2016-01-04 to 2016-05-31 (#109). Two lines of one company on one day are
    its share classes, and nothing else."""
    ciks = load_ciks()
    stays = history.merge(ciks, on=["ticker", "date_added"])
    stays = stays[stays["cik"].notna()].assign(end=lambda f: f["date_removed"].map(lambda d: d or date.max))
    pairs = stays.merge(stays, on="cik")
    pairs = pairs[(pairs["ticker_x"] < pairs["ticker_y"]) & (pairs["date_added_x"] < pairs["end_y"])
                  & (pairs["date_added_y"] < pairs["end_x"])]
    assert set(zip(pairs["ticker_x"], pairs["ticker_y"])) <= SHARE_CLASSES | WRONG_CIK
    assert "CCEP" not in set(history["ticker"])
    assert "CCE" in members_on(history, date(2016, 3, 1))


def _refresh_script():
    path = Path(__file__).resolve().parents[2] / "scripts" / "refresh_sp500_membership.py"
    spec = importlib.util.spec_from_file_location("refresh_sp500_membership", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_refresh_drops_the_reviewed_false_stays():
    script = _refresh_script()
    base = pd.DataFrame({"ticker": ["CCE", "CCEP"], "date_added": ["1998-10-08", "2016-01-04"],
                         "date_removed": ["2016-05-31", "2016-05-31"]})
    assert script.without_false_stays(base, [("CCEP", "2016-01-04")])["ticker"].tolist() == ["CCE"]
    with pytest.raises(RuntimeError, match="CCEP"):  # corrected upstream: the entry is to be removed
        script.without_false_stays(base[base["ticker"] == "CCE"])


def test_the_refresh_corrects_the_dates_of_michael_kors(history):
    script = _refresh_script()
    base = pd.DataFrame({"ticker": ["CPRI", "KORS"], "date_added": ["2016-01-04", "2013-11-13"],
                         "date_removed": ["2020-05-12", "2018-09-19"]})
    fixed = script.corrected(base)
    assert fixed.values.tolist() == [["CPRI", "2019-01-02", "2020-05-12"], ["KORS", "2013-11-13", "2019-01-02"]]
    with pytest.raises(RuntimeError, match="CORRECTED"):
        script.corrected(fixed)
    # One company, one line, every day it was in.
    for day in (date(2014, 1, 2), date(2017, 6, 1), date(2018, 12, 31), date(2019, 1, 2), date(2020, 1, 2)):
        assert len(members_on(history, day) & {"KORS", "CPRI"}) == 1


def test_the_refresh_cuts_a_shared_stay_and_adds_the_hidden_one():
    script = _refresh_script()
    base = pd.DataFrame({"ticker": ["CB", "XYZ"], "date_added": ["1996-01-02"] * 2, "date_removed": ["", "1999-01-04"]})
    result = script.with_hidden(base, [("ACE", "2010-07-15", "2016-01-15")], {("CB", "1996-01-02"): ("2016-01-15", "2016-01-19")})
    assert result.values.tolist() == [
        ["ACE", "2010-07-15", "2016-01-15"], ["CB", "1996-01-02", "2016-01-15"], ["CB", "2016-01-19", ""],
        ["XYZ", "1996-01-02", "1999-01-04"]]
    with pytest.raises(RuntimeError, match="XYZ"):  # it ended before the day it is said to change hands
        script.with_hidden(base, [], {("XYZ", "1996-01-02"): ("2001-01-02", "2001-01-02")})
    with pytest.raises(RuntimeError, match="two companies under one symbol"):
        script.with_hidden(base, [("CB", "2000-01-03", "2001-01-02")], {})
