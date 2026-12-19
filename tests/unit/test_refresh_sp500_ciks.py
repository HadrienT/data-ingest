"""scripts/refresh_sp500_ciks.py: a stay is searched under the symbol of its time (#97)."""

import importlib.util
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from data_ingest.sources._sp500_symbols import FORMER, symbol_on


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
