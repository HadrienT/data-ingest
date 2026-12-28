"""scripts/refresh_sp500_ciks.py: a stay is searched under the symbol of its time (#97)."""

import importlib.util
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from data_ingest.sources._sp500_symbols import FORMER, LISTED_AS, listed_symbol, symbol_on


@pytest.fixture(scope="module")
def ciks():
    path = Path(__file__).resolve().parents[2] / "scripts" / "refresh_sp500_ciks.py"
    spec = importlib.util.spec_from_file_location("refresh_sp500_ciks", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stays(*rows):
    return pd.DataFrame(rows, columns=["ticker", "date_added", "date_removed"])


def article(*rows):
    frame = pd.DataFrame(rows, columns=["date", "symbol", "name", "cik"])
    return frame.assign(date=pd.to_datetime(frame["date"]))


def filers(module, *rows):
    frame = pd.DataFrame(rows, columns=["cik", "name", "filed"])
    return frame.assign(filed=pd.to_datetime(frame["filed"]), norm=frame["name"].map(module.norm))


NO_CHANGES = pd.DataFrame({"date": pd.to_datetime([]), "ticker": [], "name": []})


def test_symbol_on():
    assert symbol_on("LEHMQ", date(2008, 9, 1)) == "LEH"
    assert symbol_on("SPGI", date(2012, 1, 1)) == "MHP"
    assert symbol_on("SPGI", date(2014, 1, 1)) == "MHFI"
    assert symbol_on("SPGI", date(2016, 5, 3)) == "SPGI"
    assert symbol_on("MSFT", date(2008, 1, 1)) == "MSFT"


def test_the_changes_of_symbol_are_in_order():
    for ticker, symbols in FORMER.items():
        ends = [until for _, until in symbols]
        assert None not in ends[:-1], ticker
        dated = [date.fromisoformat(e) for e in ends if e]
        assert dated == sorted(dated), ticker


def test_a_bankrupt_member_is_found_under_the_symbol_of_the_time(ciks):
    """CIKs here are made up."""
    result = ciks.resolve(
        stays(("LEHMQ", "1998-01-12", "2008-09-17")),
        article(("2008-07-01", "LEH", "Lehman Brothers", None)), NO_CHANGES, {},
        filers(ciks, (11, "LEHMAN BROTHERS HOLDINGS INC", "2008-01-29")), None)
    assert result[["cik", "cik_source"]].values.tolist() == [[11, "name"]]


def test_a_symbol_taken_over_goes_to_the_company_of_each_period(ciks):
    """WM was Washington Mutual (WAMUQ) until it failed, then Waste
    Management, which was WMI: neither gets the other's company."""
    result = ciks.resolve(
        stays(("WAMUQ", "1997-07-02", "2008-09-30"), ("WM", "1998-08-31", "")),
        article(("2008-07-01", "WM", "Washington Mutual", None), ("2008-07-01", "WMI", "Waste Management Inc.", None),
                ("2015-07-01", "WM", "Waste Management Inc.", 22)), NO_CHANGES, {},
        filers(ciks, (21, "WASHINGTON MUTUAL INC", "2008-02-29"), (22, "WASTE MANAGEMENT INC", "2008-02-19")), None)
    assert result["cik"].tolist() == [21, 22]


def test_a_removal_is_found_under_either_symbol(ciks):
    changes = pd.DataFrame({"date": pd.to_datetime(["2007-02-01"]), "ticker": ["ABK"], "name": ["Ambac Financial"]})
    result = ciks.resolve(
        stays(("ABKFQ", "2000-12-11", "2007-02-01")), article(), changes, {},
        filers(ciks, (31, "AMBAC FINANCIAL GROUP INC", "2006-03-13")), None)
    assert result["cik"].tolist() == [31]


def test_full_text_search_asks_for_the_symbol_of_the_time(ciks, monkeypatch):
    asked = []
    monkeypatch.setattr(ciks, "by_full_text", lambda fetch, ticker, end: asked.append(ticker))
    ciks.resolve(stays(("MTLQQ", "1996-01-02", "2009-06-03"), ("MXIM", "2000-05-10", "2007-09-27")), article(),
                 NO_CHANGES, {}, filers(ciks), object())
    assert asked == ["GM", "MXIM"]


def test_a_list_with_the_symbols_of_the_time_names_the_company_of_each_stay(ciks):
    """FL was Venator until 1999 (as Z) and is Foot Locker's later stay."""
    intervals = pd.DataFrame(
        [("Z", "Venator Group", "1996-01-02", "1999-01-04"), ("FL", "Foot Locker", "2016-04-04", "2019-08-09"),
         ("CS", "Cabletron Systems", "1996-01-02", "2001-08-06")], columns=["ticker", "company", "start_date", "end_date"])
    named = ciks.listed_companies(stays(("FL", "1996-01-02", "1999-01-04"), ("FL", "2016-04-04", "2019-08-09"),
                                        ("ETS", "1996-01-02", "2001-08-06"), ("XYZ", "1996-01-02", "2000-01-03")), intervals)
    assert named == {("FL", "1996-01-02"): "Venator Group", ("FL", "2016-04-04"): "Foot Locker",
                     ("ETS", "1996-01-02"): "Cabletron Systems"}
    for symbols in LISTED_AS.values():
        assert None not in [until for _, until in symbols[:-1]]
    assert listed_symbol("LEHMQ", date(2008, 9, 1)) == "LEH"


def test_a_name_beats_the_symbol_another_company_has_today(ciks):
    """AIT was Ameritech; today it is Applied Industrial Technologies, which
    filed 10-Ks in those years too. CIKs are made up."""
    key = ("AIT", "1996-01-02")
    known = filers(ciks, (41, "AMERITECH CORP /DE/", "1999-03-01"), (42, "APPLIED INDUSTRIAL TECHNOLOGIES INC", "1998-09-01"))
    result = ciks.resolve(stays((*key, "1999-10-11")), article(), NO_CHANGES, {"AIT": 42}, known, None,
                          companies={key: "Ameritech"})
    assert result[["cik", "cik_source"]].values.tolist() == [[41, "listed"]]
    result = ciks.resolve(stays((*key, "1999-10-11")), article(), NO_CHANGES, {"AIT": 42}, known, None,
                          companies={key: "Ameritech"}, reviewed={key: 43})
    assert result[["cik", "cik_source"]].values.tolist() == [[43, "reviewed"]]


def test_a_foreign_or_late_annual_report_counts_only_when_no_10k_matches(ciks):
    key = ("RD", "1996-01-02")
    known = filers(ciks, (51, "ROYAL DUTCH PETROLEUM CO", "2002-04-01")).assign(is_10k=False)
    args = (stays((*key, "2002-07-22")), article(), NO_CHANGES, {}, known, None)
    assert ciks.resolve(*args, companies={key: "Royal Dutch Petroleum"})["cik"].tolist() == [51]
    assert ciks.resolve(*args)["cik_source"].tolist() == ["unresolved"]


def test_a_committed_cik_goes_only_when_something_better_contradicts_it(ciks):
    rows = [("A", 1, "wikipedia"), ("B", 1, "edgar-ticker"), ("C", 1, "wikipedia"), ("D", None, "unresolved"), ("E", 1, "name")]
    committed = pd.DataFrame([(t, "2000-01-03", c, s) for t, c, s in rows], columns=["ticker", "date_added", "cik", "cik_source"])
    found = [("A", 2, "listed"), ("B", 2, "listed"), ("C", 2, "reviewed"), ("D", 2, "listed"), ("E", 1, "listed")]
    result = pd.DataFrame([(t, "2000-01-03", c, s) for t, c, s in found], columns=committed.columns)
    kept = ciks.keep_committed(result, committed)
    assert kept[["ticker", "cik", "cik_source"]].values.tolist() == [
        ["A", 1, "wikipedia"], ["B", 2, "listed"], ["C", 2, "reviewed"], ["D", 2, "listed"], ["E", 1, "name"]]
