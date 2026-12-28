"""sec-split-costs and fundamentals-items against a real Postgres: which
filings are read, and how a verified sum becomes a cost of goods sold.

Every table lives in a test schema, dropped afterwards; EDGAR is not called."""

import dataclasses
from datetime import date, timedelta

import pandas as pd
import psycopg
import pytest

from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.sources import sec_split_costs
from data_ingest.sources._sec_common import EdgarUnavailable
from data_ingest.sources._xbrl import Fact, FilingXbrl
from data_ingest.sources.fundamentals_items import FundamentalsItems
from data_ingest.sources.sec_fundamentals import SecFundamentals
from data_ingest.sources.sec_split_costs import SecSplitCosts

pytestmark = pytest.mark.postgres

SCHEMA = "test_sec_split_costs"
FACTS = dataclasses.replace(SecFundamentals.table, schema=SCHEMA)
START, END = date(2023, 1, 1), date(2023, 12, 31)
OLD, NEW = date(2024, 2, 20), date.today() - timedelta(days=3)


class _Splits(SecSplitCosts):
    table = dataclasses.replace(SecSplitCosts.table, schema=SCHEMA)
    facts = (SCHEMA, "sec_facts")


class _Items(FundamentalsItems):
    table = dataclasses.replace(FundamentalsItems.table, schema=SCHEMA)
    facts = (SCHEMA, "sec_facts")
    split_costs = (SCHEMA, "sec_split_costs")


@pytest.fixture(scope="module")
def db():
    try:
        with psycopg.connect(dsn(), connect_timeout=3):
            pass
    except Exception as exc:
        pytest.skip(f"No Postgres reachable at {dsn()}: {exc}")
    return Database(dsn())


@pytest.fixture(autouse=True)
def clean(db):
    def drop():
        with db.connect() as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE')
    drop()
    yield
    drop()


@pytest.fixture(autouse=True)
def edgar(monkeypatch):
    """Filings by accession, and the list of those asked for."""
    filings, asked = {}, []

    def fetch(client, cik, accession):
        asked.append(accession)
        return filings.get(accession)

    monkeypatch.setattr(sec_split_costs, "SecClient", lambda: None)
    monkeypatch.setattr(sec_split_costs, "fetch_filing", fetch)
    return filings, asked


def _filing(products, services, total):
    def fact(concept, value, member=None):
        dimensions = (("srt:ProductOrServiceAxis", member),) if member else ()
        return Fact(f"us-gaap:{concept}", START, END, dimensions, float(value), 0, "USD")
    return FilingXbrl(
        [fact("NetIncomeLoss", 10), fact("CostsAndExpenses", total), fact("SellingGeneralAndAdministrativeExpense", 50),
         fact("CostOfRevenue", products, "us-gaap:ProductMember"),
         fact("CostOfRevenue", services, "us-gaap:ServiceMember")],
        {"s": {"us-gaap:CostsAndExpenses": [("us-gaap:CostOfRevenue", 1.0),
                                            ("us-gaap:SellingGeneralAndAdministrativeExpense", 1.0)]}})


def _write_facts(db, *filings):
    """(accession, filed, form, {concept: value}) of one fiscal year."""
    rows = [{
        "cik": 1, "tickers": "ABC", "taxonomy": "us-gaap", "concept": concept, "unit": "USD", "period_start": START,
        "period_end": END, "duration_days": (END - START).days, "value": float(value), "fiscal_year": 2023,
        "fiscal_period": "FY", "form": form, "filed": filed, "accession": accession, "frame": None,
    } for accession, filed, form, values in filings for concept, value in values.items()]
    db.ensure_table(FACTS, SecFundamentals.write_mode)
    db.write(FACTS, pd.DataFrame(rows, columns=FACTS.column_names), SecFundamentals.write_mode)


def _query(db, query):
    with db.connect() as conn:
        return conn.execute(query.format(s=SCHEMA)).fetchall()


def test_only_the_10ks_without_a_total_cost_are_read(db, edgar):
    filings, asked = edgar
    income = {"NetIncomeLoss": 10, "Revenues": 1000}
    _write_facts(db, ("no-cost", NEW, "10-K", income), ("tagged", NEW, "10-K", {**income, "CostOfRevenue": 600}),
                 ("quarter", NEW, "10-Q", income), ("old", OLD, "10-K", income))
    filings["no-cost"] = _filing(600, 300, 950)
    run_source(db, _Splits(), Window.everything())
    assert asked == ["old", "no-cost"]
    assert _query(db, "SELECT accession, status, value FROM {s}.sec_split_costs WHERE accession = 'no-cost'") == [
        ("no-cost", "verified", 900)]
    assert _query(db, "SELECT accession, status, value, detail FROM {s}.sec_split_costs WHERE accession = 'old'") == [
        ("old", "no_split_cost", None, "no XBRL instance")]


def test_a_routine_run_reads_the_recent_10ks_and_those_never_read(db, edgar):
    _, asked = edgar
    income = {"NetIncomeLoss": 10, "Revenues": 1000}
    _write_facts(db, ("old", OLD, "10-K", income))
    run_source(db, _Splits(), Window.recent(30))  # no table yet
    _write_facts(db, ("old", OLD, "10-K", income), ("older", OLD - timedelta(days=365), "10-K", income),
                 ("new", NEW, "10-K", income))
    asked.clear()
    run_source(db, _Splits(), Window.recent(30))
    assert asked == ["older", "new"]
    asked.clear()
    run_source(db, _Splits(), Window.recent(30))
    assert asked == ["new"]


def _broken(monkeypatch, failures):
    """EDGAR fails `failures[accession]` times for a filing. Returns those asked for."""
    asked = []

    def fetch(client, cik, accession):
        asked.append(accession)
        if failures.get(accession, 0) > 0:
            failures[accession] -= 1
            raise EdgarUnavailable("HTTP 502")
        return None

    monkeypatch.setattr(sec_split_costs, "fetch_filing", fetch)
    return asked


def test_a_filing_edgar_does_not_serve_is_skipped_and_read_later(db, monkeypatch, caplog):
    income = {"NetIncomeLoss": 10}
    _write_facts(db, *((a, OLD, "10-K", income) for a in ("a", "b", "c")))
    asked = _broken(monkeypatch, {"a": 1, "b": 2})
    run_source(db, _Splits(), Window.everything())
    assert asked == ["a", "b", "c", "a", "b"]  # once more at the end
    assert _query(db, "SELECT accession FROM {s}.sec_split_costs ORDER BY 1") == [("a",), ("c",)]
    assert "1 of 3 filings not read, left to the next run: 1 b" in caplog.text
    asked.clear()
    run_source(db, _Splits(), Window.recent(30))
    assert asked == ["b"]


def test_many_filings_still_unreadable_at_the_end_do_not_fail_the_run(db, monkeypatch, caplog):
    # Never enough in a row to stop the first pass; all in a row in the second.
    names = [f"f{i:02d}" for i in range(2 * sec_split_costs.MAX_FAILURES_IN_A_ROW + 4)]
    bad = names[1::2]
    _write_facts(db, *((a, OLD, "10-K", {"NetIncomeLoss": 10}) for a in names))
    _broken(monkeypatch, {a: 9 for a in bad})
    run_source(db, _Splits(), Window.everything())
    assert [a for a, in _query(db, "SELECT accession FROM {s}.sec_split_costs ORDER BY 1")] == names[::2]
    assert f"{len(bad)} of {len(names)} filings not read" in caplog.text


def test_a_failed_reread_keeps_the_row_already_stored(db, edgar, monkeypatch):
    edgar[0]["a"] = _filing(600, 300, 950)
    _write_facts(db, ("a", OLD, "10-K", {"NetIncomeLoss": 10}))
    run_source(db, _Splits(), Window.everything())
    _broken(monkeypatch, {"a": 9})
    run_source(db, _Splits(), Window.everything())
    assert _query(db, "SELECT status, value FROM {s}.sec_split_costs") == [("verified", 900)]


def test_the_run_stops_when_edgar_is_down_and_keeps_what_it_read(db, monkeypatch):
    names = [f"f{i:02d}" for i in range(2 + sec_split_costs.MAX_FAILURES_IN_A_ROW)]
    _write_facts(db, *((a, OLD, "10-K", {"NetIncomeLoss": 10}) for a in names))
    asked = _broken(monkeypatch, {a: 9 for a in names[1:]})
    with pytest.raises(EdgarUnavailable, match="without --full"):
        run_source(db, _Splits(), Window.everything())
    assert asked == names[:-1]
    assert _query(db, "SELECT accession FROM {s}.sec_split_costs") == [("f00",)]


def test_every_10k_of_a_company_with_partial_totals_is_read(db, edgar, monkeypatch):
    monkeypatch.setattr(sec_split_costs, "PARTIAL_TOTALS", (1,))
    _write_facts(db, ("tagged", NEW, "10-K", {"NetIncomeLoss": 10, "CostOfRevenue": 600}))
    run_source(db, _Splits(), Window.recent(30))
    assert edgar[1] == ["tagged"]


def test_a_verified_sum_gives_the_gross_profit_and_a_refused_one_nothing(db, edgar):
    filings, _ = edgar
    income = {"NetIncomeLoss": 10, "Revenues": 1000}
    _write_facts(db, ("good", OLD, "10-K", income), ("bad", OLD, "10-K/A", income))
    filings["good"], filings["bad"] = _filing(600, 300, 950), _filing(600, 300, 1000)
    run_source(db, _Items(), Window.everything())  # before the split costs are read: no table yet
    assert _query(db, "SELECT * FROM {s}.items WHERE item IN ('cost_of_goods_sold', 'gross_profit')") == []

    run_source(db, _Splits(), Window.everything())
    assert dict(_query(db, "SELECT accession, status FROM {s}.sec_split_costs")) == {
        "good": "verified", "bad": "not_adding_up"}
    # A routine run recomputes the old filing whose cost has just been
    # verified, once.
    assert run_source(db, _Items(), Window.recent(30)) == 4
    assert sorted(_query(db, "SELECT accession, item, value FROM {s}.items WHERE item IN "
                             "('cost_of_goods_sold', 'gross_profit')")) == [
        ("good", "cost_of_goods_sold", 900), ("good", "gross_profit", 100)]
    assert run_source(db, _Items(), Window.recent(30)) == 0
