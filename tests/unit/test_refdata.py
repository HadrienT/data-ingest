"""Reference data (#43): product terms against the exchanges' specifications,
quant-trading's contract keys, the futures listing rule, the calendars and
the dataset coverage declarations. No database."""

import dataclasses
from datetime import date, datetime, timezone
from decimal import Decimal

import pandas as pd
import pytest

from data_ingest.core.source import Source
from data_ingest.core.spec import Column, Dataset, TableSpec
from data_ingest.registry import all_sources
from data_ingest.sources import _derivatives as d
from data_ingest.sources.derivative_contracts import check_adjusted_roots, futures_rows, last_trading_day, option_rows
from data_ingest.sources.exchange_calendars import sessions

D = Decimal

#: The exchanges' contract specifications, written down independently of
#: `_derivatives.PRODUCTS` (CME and Cboe product pages, OCC; the same values
#: as quant-trading's products/specs.py, read 2026-12-11):
#: (multiplier, minimum tick, exchange, exercise, settlement, time).
EXCHANGE_SPECS = {
    "ES": (D(50), D("0.25"), "CME", None, "cash", "am"),
    "MES": (D(5), D("0.25"), "CME", None, "cash", "am"),
    "NQ": (D(20), D("0.25"), "CME", None, "cash", "am"),
    "MNQ": (D(2), D("0.25"), "CME", None, "cash", "am"),
    "RTY": (D(50), D("0.10"), "CME", None, "cash", "am"),
    "M2K": (D(5), D("0.10"), "CME", None, "cash", "am"),
    "SPX": (D(100), D("0.05"), "CBOE", "european", "cash", "am"),
    "SPXW": (D(100), D("0.05"), "CBOE", "european", "cash", "pm"),
    "SPXO": (D(100), D("0.05"), "CBOE", "european", "cash", "am"),
    "XSP": (D(100), D("0.01"), "CBOE", "european", "cash", "pm"),
}


@pytest.mark.parametrize("root", sorted(EXCHANGE_SPECS))
def test_each_known_product_matches_its_exchange_specification(root):
    p = d.PRODUCTS[root]
    assert (p.multiplier, p.tick_size, p.exchange, p.exercise_style, p.settlement_type, p.settlement_time) \
        == EXCHANGE_SPECS[root]


def test_equity_options_are_american_physical_100_shares():
    for root in d.EQUITY_ROOTS:
        p = d.PRODUCTS[root]
        assert (p.multiplier, p.exercise_style, p.settlement_type, p.settlement_time, p.exchange) \
            == (D(100), "american", "physical", None, "SMART")
        assert p.tick_size == D("0.01")
        assert (p.tick_threshold, p.tick_above) == ((None, None) if root in d.PENNY_THROUGHOUT else (D(3), D("0.05")))


def test_every_option_class_of_the_chain_universe_is_a_product():
    from data_ingest.sources.options_chain import DEFAULT_TICKERS

    assert {t for t in DEFAULT_TICKERS if not t.startswith("^")} <= set(d.PRODUCTS)


def test_keys_are_quant_tradings():
    # quant_trading.domain.contracts.Contract.key
    assert d.contract_key(d.PRODUCTS["MES"], date(2027, 3, 19)) == "FUT:CME:MES:USD:20270319"
    assert d.contract_key(d.PRODUCTS["SPXW"], date(2026, 12, 18), "C", D("6000.000")) == "OPT:CBOE:SPXW:USD:20261218:C:6000"
    assert d.contract_key(d.PRODUCTS["AAPL"], date(2027, 1, 15), "P", D("252.5")) == "OPT:SMART:AAPL:USD:20270115:P:252.5"
    assert d.contract_key(d.PRODUCTS["AAPL"], date(2027, 1, 15), "P", D("10"), D(150)).endswith(":P:10:x150")


def test_occ_symbol_is_osi():
    assert d.occ_symbol("SPY", date(2026, 12, 18), "C", D("500")) == "SPY   261218C00500000"
    assert d.occ_symbol("SPXW", date(2026, 12, 18), "P", D("6012.5")) == "SPXW  261218P06012500"
    assert len(d.occ_symbol("AAPL", date(2027, 1, 15), "C", D("1"))) == 21


def test_quarterly_expiry_is_the_third_friday_or_the_session_before():
    assert d.third_friday(2027, 3) == date(2027, 3, 19)
    assert d.quarterly_expiry(2027, 3) == date(2027, 3, 19)
    # 19 June 2026 is Juneteenth: NYSE closed, settlement on the Thursday.
    assert d.quarterly_expiry(2026, 6) == date(2026, 6, 18)


def test_futures_rows_follow_the_cycle_from_each_product_start():
    rows = futures_rows(date(2019, 1, 1), date(2019, 12, 31))
    mes = [r for r in rows if r["trading_class"] == "MES"]
    # Micro E-minis launched on 6 May 2019: June is their first expiry.
    assert [r["expiry"] for r in mes] == [date(2019, 6, 21), date(2019, 9, 20), date(2019, 12, 20)]
    assert all(r["valid_from"] == date(2019, 5, 6) for r in mes)  # not before the launch
    es = [r for r in rows if r["trading_class"] == "ES"]
    assert len(es) == 4 and all(r["valid_to"] == r["expiry"] == r["last_trading_day"] for r in es)
    assert es[-1]["valid_from"] == date(2018, 12, 20)  # a year before the expiry
    assert all(r["valid_from"] <= r["expiry"] for r in rows)


def test_am_settled_options_stop_trading_the_session_before():
    # April 2025: Good Friday on the 18th, the monthly expiry on Thursday 17.
    assert last_trading_day(d.PRODUCTS["SPX"], date(2025, 4, 17)) == date(2025, 4, 16)
    assert last_trading_day(d.PRODUCTS["SPX"], date(2026, 12, 18)) == date(2026, 12, 17)
    assert last_trading_day(d.PRODUCTS["SPXW"], date(2026, 12, 18)) == date(2026, 12, 18)
    # Cboe's notice of the launch: 17 November for the 18 November series.
    assert last_trading_day(d.PRODUCTS["SPXO"], date(2026, 11, 18)) == date(2026, 11, 17)
    assert last_trading_day(d.PRODUCTS["ES"], date(2026, 12, 18)) == date(2026, 12, 18)


def test_a_strike_no_contract_can_have_is_not_a_listed_contract():
    # #124's strikes, on the root that is read from its first snapshot (#130): stored, they would stay for good.
    seen = pd.DataFrame([(root, date(2027, 1, 20), "call", strike, date(2026, 12, 1)) for root, strike in (
        ("SPXO", 7000.0), ("SPXO", 180.80), ("SPXO", 1_265_091.25), ("NVDA", 114.29), ("NVDA", 114.2857))],
        columns=["root", "expiry", "option_type", "strike", "first_seen"])
    rows, unknown = option_rows(seen)
    assert unknown == 0
    # A split's strike, given with more decimals than an OSI symbol has, is still rounded to it.
    assert [r["occ_symbol"] for r in rows] == ["SPXO  270120C07000000", "NVDA  270120C00114290", "NVDA  270120C00114286"]


def test_option_rows_from_the_chain():
    seen = pd.DataFrame([
        ("SPXW", date(2026, 12, 18), "call", 6000.0, date(2026, 11, 2)),
        ("AAPL", date(2027, 1, 15), "put", 252.49999999, date(2026, 10, 5)),
        ("AAPL1", date(2027, 1, 15), "put", 250.0, date(2026, 10, 5)),
        ("SPXZ", date(2026, 12, 18), "put", 6000.0, date(2026, 10, 5)),
    ], columns=["root", "expiry", "option_type", "strike", "first_seen"])
    rows, unknown = option_rows(seen)
    assert unknown == 2
    assert [r["contract_key"] for r in rows] == ["OPT:CBOE:SPXW:USD:20261218:C:6000", "OPT:SMART:AAPL:USD:20270115:P:252.5"]
    assert rows[0]["occ_symbol"] == "SPXW  261218C06000000"
    assert rows[1]["valid_from"] == date(2026, 10, 5) and rows[1]["valid_to"] == date(2027, 1, 15)
    assert rows[1]["strike"] == D("252.5")


#: Two adjustment memos as OCC published them (exchanges' copies, read
#: 2026-12-15): the facts `OCC_MEMOS` holds.
APPLE_SPLIT = d.OccMemo(47369, ("AAPL", "2AAPL"), date(2020, 8, 31), "APPLE INC. - 4 FOR 1 STOCK SPLIT")
ANADARKO = d.OccMemo(45472, ("OXY1", "1OXY1", "2OXY1"), date(2019, 8, 9),
                     "ANADARKO PETROLEUM CORPORATION - CONTRACT ADJUSTMENT")


def test_adjusted_roots_are_those_with_a_digit():
    assert all(d.is_adjusted_root(r) for r in ("AAPL1", "2AAPL", "OXY1", "1OXY1"))
    assert not any(d.is_adjusted_root(r) for r in ("AAPL", "SPXW", "SPXO", "BRKB"))
    assert not any(d.is_adjusted_root(r) for r, p in d.PRODUCTS.items() if p.sec_type == "OPT")


def test_an_adjusted_root_needs_a_memo_in_effect_when_seen():
    seen = {"SPXW": date(2026, 11, 2), "AAPL": date(2020, 1, 2), "OXY1": date(2019, 8, 9),
            "1OXY1": date(2019, 8, 8), "TSLA1": date(2026, 12, 1)}
    memos = (APPLE_SPLIT, ANADARKO)
    assert d.unexplained_adjusted_roots(seen, memos) == {
        "1OXY1": "seen from 2019-08-08, before memo #45472 takes effect on 2019-08-09",
        "TSLA1": "seen from 2026-12-01, no OCC memo names it",
    }
    assert d.unexplained_adjusted_roots({"OXY1": date(2019, 9, 3)}, memos) == {}
    # No memo is copied yet: every adjusted root is reported.
    assert d.OCC_MEMOS == ()
    assert list(d.unexplained_adjusted_roots({"OXY1": date(2019, 9, 3)})) == ["OXY1"]


def test_the_run_fails_on_an_adjusted_root_without_a_memo(caplog):
    seen = pd.DataFrame([
        ("SPXW", date(2026, 12, 18), "call", 6000.0, date(2026, 11, 2)),
        ("AAPL1", date(2027, 1, 15), "put", 250.0, date(2026, 10, 7)),
        ("AAPL1", date(2027, 1, 15), "call", 250.0, date(2026, 10, 5)),
    ], columns=["root", "expiry", "option_type", "strike", "first_seen"])
    with pytest.raises(RuntimeError, match=r"1 adjusted roots without an OCC memo \(AAPL1\)"):
        check_adjusted_roots(seen)
    assert "adjusted root AAPL1 seen from 2026-10-05, no OCC memo names it" in caplog.text
    check_adjusted_roots(seen[seen["root"] == "SPXW"])
    check_adjusted_roots(seen.iloc[0:0])


def test_which_splits_keep_the_contract_and_which_need_a_memo():
    day = date(2026, 12, 7)
    splits = [d.Split("AAPL", day, r) for r in (4.0, 10.0, 2.0, 1.5, 0.1, 1.281, 1.998)]
    assert [s.ratio for s in splits if s.keeps_the_contract] == [4.0, 10.0, 2.0]
    assert [s.ratio for s in d.unexplained_splits(splits)] == [1.5, 0.1, 1.281, 1.998]
    memo = d.OccMemo(50000, ("AAPL1", "2AAPL1"), day, "APPLE INC. - 3 FOR 2 STOCK SPLIT")
    assert d.unexplained_splits(splits, (memo,)) == []
    assert len(d.unexplained_splits(splits, (dataclasses.replace(memo, effective=date(2026, 12, 8)),))) == 4
    assert len(d.unexplained_splits(splits, (dataclasses.replace(memo, roots=("APLE1",)),))) == 4


def test_calendars():
    nyse = sessions("NYSE", date(2026, 11, 25), date(2026, 11, 30)).set_index("day")
    assert date(2026, 11, 26) not in nyse.index  # Thanksgiving
    friday = nyse.loc[date(2026, 11, 27)]
    assert friday["early_close"] and friday["close_at"] == datetime(2026, 11, 27, 18, 0, tzinfo=timezone.utc)
    assert not nyse.loc[date(2026, 11, 30), "early_close"]
    assert date(2025, 1, 9) not in set(sessions("NYSE", date(2025, 1, 8), date(2025, 1, 10))["day"])
    cme = sessions("CME", date(2026, 11, 30), date(2026, 11, 30)).iloc[0]
    # CME's equity session opens the evening before its trading date.
    assert cme["open_at"] == datetime(2026, 11, 29, 23, 0, tzinfo=timezone.utc)
    cboe = sessions("CBOE", date(2026, 11, 30), date(2026, 11, 30)).iloc[0]
    assert cboe["close_at"] == datetime(2026, 11, 30, 21, 15, tzinfo=timezone.utc)


class _Stub(Source):
    name = "stub"
    table = TableSpec("s", "t", (Column("date", "DATE"), Column("root", "TEXT"), Column("day", "DATE")),
                      primary_key=("date", "root"))

    def fetch(self, window):
        return pd.DataFrame()


def test_dataset_defaults_and_declarations():
    assert _Stub().datasets() == [Dataset("stub", "date")]

    class Declared(_Stub):
        coverage = (Dataset("cme_settlements_es", where=(("root", "ES"),)), Dataset("by_day", "day"))

    assert Declared().datasets() == [Dataset("cme_settlements_es", "date", (("root", "ES"),)), Dataset("by_day", "day")]

    class Out(_Stub):
        coverage = ()

    assert Out().datasets() == []


def test_dataset_names_are_unique_and_refdata_opts_out():
    names = [ds.name for s in all_sources() for ds in s.datasets()]
    assert len(names) == len(set(names))
    assert "sp500-prices" in names and "exchange-calendars" not in names and "derivative-contracts" not in names
