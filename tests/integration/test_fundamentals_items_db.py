"""fundamentals-items and fundamentals-item-coverage against a real Postgres:
a routine run recomputes the filings of its window whole, a recompute
replaces a filing's rows, and the coverage reads both tables.

Every table lives in a test schema, dropped afterwards."""

import dataclasses
from datetime import date

import pandas as pd
import psycopg
import pytest

from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.sources.fundamentals_item_coverage import FundamentalsItemCoverage
from data_ingest.sources.fundamentals_items import FundamentalsItems
from data_ingest.sources.sec_fundamentals import SecFundamentals

pytestmark = pytest.mark.postgres

SCHEMA = "test_fundamentals_items"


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


FACTS = dataclasses.replace(SecFundamentals.table, schema=SCHEMA)
FACTS_MODE = SecFundamentals.write_mode


class _Items(FundamentalsItems):
    table = dataclasses.replace(FundamentalsItems.table, schema=SCHEMA)
    facts = (SCHEMA, "sec_facts")


class _Coverage(FundamentalsItemCoverage):
    table = dataclasses.replace(FundamentalsItemCoverage.table, schema=SCHEMA)
    items_table = f"{SCHEMA}.items"
    membership_table = f"{SCHEMA}.sp500_membership"


def _fact(concept, value, accession, filed, end=date(2023, 12, 31), days=0, cik=1, tickers="ABC",
          taxonomy="us-gaap", unit="USD"):
    return {
        "cik": cik, "tickers": tickers, "taxonomy": taxonomy, "concept": concept, "unit": unit,
        "period_start": None if days == 0 else end - pd.Timedelta(days=days), "period_end": end,
        "duration_days": days, "value": float(value), "fiscal_year": end.year, "fiscal_period": "FY",
        "form": "10-K", "filed": filed, "accession": accession, "frame": None,
    }


def _write_facts(db, rows):
    db.ensure_table(FACTS, FACTS_MODE)
    frame = pd.DataFrame(rows, columns=FACTS.column_names)
    frame["fiscal_year"] = frame["fiscal_year"].astype("Int64")
    db.write(FACTS, frame, FACTS_MODE)


def _items(db):
    with db.connect() as conn:
        return {(r[0], r[1]): r[2] for r in conn.execute(
            f"SELECT accession, item, value FROM {SCHEMA}.items").fetchall()}


def test_items_are_computed_per_filing_and_replaced_by_a_recompute(db):
    old, new = date(2024, 2, 20), date.today()
    _write_facts(db, [
        _fact("StockholdersEquity", 1000, "acc-1", old),
        _fact("PreferredStockValue", 30, "acc-1", old),
        _fact("Revenues", 500, "acc-1", old, days=364),
        _fact("StockholdersEquity", 1100, "acc-2", new, end=date(2024, 12, 31)),
    ])
    assert run_source(db, _Items(), Window.everything()) == 6
    assert _items(db) == {
        ("acc-1", "stockholders_equity"): 1000, ("acc-1", "preferred_stock"): 30,
        ("acc-1", "book_equity"): 970, ("acc-1", "revenue"): 500,
        ("acc-2", "stockholders_equity"): 1100, ("acc-2", "book_equity"): 1100,
    }

    # A later fact of acc-2 (an amendment of the same filing's tags): the
    # routine run recomputes acc-2 whole and leaves acc-1 alone.
    _write_facts(db, [_fact("DeferredIncomeTaxLiabilitiesNet", 50, "acc-2", new, end=date(2024, 12, 31))])
    assert run_source(db, _Items(), Window.recent(30)) == 3
    items = _items(db)
    assert items[("acc-2", "book_equity")] == 1150
    assert items[("acc-1", "book_equity")] == 970

    # The tag is withdrawn: the recompute of the filing drops its row.
    with db.connect() as conn:
        conn.execute(f"DELETE FROM {SCHEMA}.sec_facts WHERE concept = 'DeferredIncomeTaxLiabilitiesNet'")
    run_source(db, _Items(), Window.recent(30))
    items = _items(db)
    assert ("acc-2", "deferred_taxes") not in items
    assert items[("acc-2", "book_equity")] == 1100


def test_coverage_reads_items_and_membership(db):
    _write_facts(db, [_fact("StockholdersEquity", 1000, "acc-1", date(2024, 2, 20))])
    run_source(db, _Items(), Window.everything())
    with db.connect() as conn:
        conn.execute(
            f"CREATE TABLE {SCHEMA}.sp500_membership (ticker TEXT, date_added DATE, date_removed DATE, as_of DATE)")
        conn.execute(
            f"INSERT INTO {SCHEMA}.sp500_membership VALUES "
            f"('ABC', '2000-01-01', NULL, '2026-01-01'), ('XYZ', '2000-01-01', NULL, '2026-01-01'), "
            # An older refresh's row, which the latest as_of supersedes.
            f"('OLD', '2000-01-01', NULL, '2025-01-01')")
    assert run_source(db, _Coverage(), Window.recent(0)) > 0
    with db.connect() as conn:
        row = conn.execute(
            f"SELECT members, members_with_facts, members_with_item, share FROM {SCHEMA}.item_coverage "
            f"WHERE year = 2024 AND item = 'book_equity'").fetchone()
    assert row == (2, 1, 1, 0.5)


def test_a_routine_run_computes_old_filings_never_computed(db):
    # A company sec-fundamentals has just backfilled: its filings are years old.
    _write_facts(db, [_fact("Assets", 5000, "acc-old", date(2015, 2, 20), end=date(2014, 12, 31))])
    assert run_source(db, _Items(), Window.recent(30)) == 1
    assert run_source(db, _Items(), Window.recent(30)) == 0  # computed: no longer due


def test_a_filing_with_share_counts_only_gives_shares_outstanding(db):
    filed = date(2024, 2, 20)
    _write_facts(db, [
        _fact("EntityCommonStockSharesOutstanding", 1000, "acc-1", filed, end=date(2024, 2, 10),
              taxonomy="dei", unit="shares"),
        _fact("CommonStockSharesOutstanding", 990, "acc-1", filed, unit="shares"),
        _fact("CommonStockSharesOutstanding", 900, "acc-2", date(2023, 2, 20), end=date(2022, 12, 31),
              unit="shares"),
    ])
    assert run_source(db, _Items(), Window.recent(30)) == 2
    assert _items(db) == {("acc-1", "shares_outstanding"): 1000, ("acc-2", "shares_outstanding"): 900}
