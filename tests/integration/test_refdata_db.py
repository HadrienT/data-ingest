"""The reference data against a real Postgres (#43): the dated versions
cannot overlap, the contracts are inserted once, the calendar's coverage is
written with its sessions, the coverage reads each dataset's last day.

Every table lives in test schemas, dropped afterwards."""

import dataclasses
import datetime

import pandas as pd
import psycopg
import pytest

from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.core.runner import run_source
from data_ingest.core.source import Source, Window
from data_ingest.core.spec import Column, Dataset, TableSpec
from data_ingest.sources import dataset_coverage, derivative_contracts
from data_ingest.sources.derivative_contracts import DerivativeContracts
from data_ingest.sources.derivative_products import DerivativeProducts
from data_ingest.sources.exchange_calendars import ExchangeCalendars
from data_ingest.sources.final_settlements import FinalSettlements
from data_ingest.sources.options_chain import OptionsChainSnapshot

pytestmark = pytest.mark.postgres

REF, OPT = "test_refdata", "test_refdata_options"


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
            for schema in (REF, OPT):
                conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
    drop()
    yield
    drop()


class _Products(DerivativeProducts):
    table = dataclasses.replace(DerivativeProducts.table, schema=REF)


class _Contracts(DerivativeContracts):
    table = dataclasses.replace(DerivativeContracts.table, schema=REF)
    chain = (OPT, "chain_snapshot")
    splits = (REF, "splits")


class _Chain(OptionsChainSnapshot):
    table = dataclasses.replace(OptionsChainSnapshot.table, schema=OPT)


class _Calendars(ExchangeCalendars):
    table = dataclasses.replace(ExchangeCalendars.table, schema=REF)


def test_products_cannot_have_two_versions_valid_on_one_day(db):
    assert run_source(db, _Products(), Window.recent(0)) > 0
    assert run_source(db, _Products(), Window.recent(0)) > 0  # replaced, not doubled
    with db.connect() as conn:
        assert conn.execute(f"SELECT count(*) FROM {REF}.products WHERE trading_class = 'ES'").fetchone()[0] == 1
        assert conn.execute(f"SELECT multiplier FROM {REF}.products WHERE trading_class = 'MES'").fetchone()[0] == 5
    with pytest.raises(psycopg.errors.ExclusionViolation), db.connect() as conn:
        conn.execute(
            f"INSERT INTO {REF}.products SELECT trading_class, DATE '2020-01-01', valid_to, sec_type, symbol, exchange, "
            f"currency, multiplier, tick_size, tick_threshold, tick_above, exercise_style, settlement_type, "
            f"settlement_time, timezone, deliverable, note FROM {REF}.products WHERE trading_class = 'ES'"
        )


def _chain_rows(day, root="SPXW", strikes=(6000.0, 6015)):
    return pd.DataFrame([{
        "date": day, "ticker": "^SPX", "expiry": datetime.date(2026, 12, 18), "root": root,
        "contract_symbol": None, "last_trade_date": None, "option_type": side, "strike": k,
        "bid": 1.0, "ask": 1.1, "last_price": None, "volume": 0, "open_interest": 0, "implied_volatility": None,
    } for k in strikes for side in ("call", "put")])


def test_spxo_settlements_follow_the_stored_contracts(db):
    """#139: the expiries of refdata.contracts in the window, and none when
    the table does not exist yet."""
    class _Settlements(FinalSettlements):
        table = dataclasses.replace(FinalSettlements.table, schema=REF)
        contracts = (REF, "contracts")

    files = {"SET": "DATE,SET\n11/18/2026,7101.5\n", "SPX": "DATE,SPX\n11/18/2026,7110.0\n"}
    source = _Settlements(get=lambda url: files.get(url.rsplit("/", 1)[1].split("_")[0], "DATE,X\n"))
    day = datetime.date(2026, 11, 18)
    window = Window(start=day, end=day)
    assert {c for f in source.frames(db, window) for c in f["trading_class"]} == {"SPXW"}
    with db.connect() as conn:
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {REF}")
        conn.execute(f"CREATE TABLE {REF}.contracts (trading_class TEXT, expiry DATE)")
        conn.execute(f"INSERT INTO {REF}.contracts VALUES ('SPXO', '2026-11-18'), ('SPXO', '2026-11-18'), "
                     "('SPXO', '2026-12-16'), ('SPXW', '2026-11-18')")
    assert run_source(db, source, window) == 2
    with db.connect() as conn:
        assert conn.execute(f"SELECT trading_class, value::text FROM {REF}.final_settlements ORDER BY 1").fetchall() == [
            ("SPXO", "7101.5"), ("SPXW", "7110.0")]


def test_contracts_are_inserted_once_and_never_overlap(db):
    chain = _Chain()
    db.ensure_table(chain.table, chain.write_mode, companions=chain.ensure_companions)
    db.write(chain.table, _chain_rows(datetime.date(2026, 12, 1)), chain.write_mode)
    db.write(chain.table, _chain_rows(datetime.date(2026, 12, 2), strikes=(6000.0, 6015, 6100.0)), chain.write_mode)

    contracts = _Contracts()
    first = run_source(db, contracts, Window.everything())
    assert first > 6
    assert run_source(db, contracts, Window.everything()) == 0  # nothing new
    with db.connect() as conn:
        rows = dict(conn.execute(
            f"SELECT contract_key, valid_from FROM {REF}.contracts WHERE trading_class = 'SPXW'").fetchall())
        assert rows == {
            "OPT:CBOE:SPXW:USD:20261218:C:6000": datetime.date(2026, 12, 1),
            "OPT:CBOE:SPXW:USD:20261218:P:6000": datetime.date(2026, 12, 1),
            "OPT:CBOE:SPXW:USD:20261218:C:6015": datetime.date(2026, 12, 1),
            "OPT:CBOE:SPXW:USD:20261218:P:6015": datetime.date(2026, 12, 1),
            "OPT:CBOE:SPXW:USD:20261218:C:6100": datetime.date(2026, 12, 2),
            "OPT:CBOE:SPXW:USD:20261218:P:6100": datetime.date(2026, 12, 2),
        }
        assert conn.execute(
            f"SELECT count(*) FROM {REF}.contracts WHERE contract_key = 'FUT:CME:ES:USD:20261218'").fetchone()[0] == 1

    # An adjustment is a new version: the old one closed, the next one after.
    with db.connect() as conn:
        key = "OPT:CBOE:SPXW:USD:20261218:C:6000"
        conn.execute(f"UPDATE {REF}.contracts SET valid_to = '2026-12-09' WHERE contract_key = %s", (key,))
        conn.execute(
            f"INSERT INTO {REF}.contracts (contract_key, valid_from, valid_to, sec_type, symbol, trading_class, "
            f"exchange, currency, multiplier, tick_size, expiry, last_trading_day, timezone, settlement_type, "
            f"deliverable, origin) SELECT contract_key, '2026-12-10', expiry, sec_type, symbol, trading_class, "
            f"exchange, currency, multiplier, tick_size, expiry, last_trading_day, timezone, settlement_type, "
            f"deliverable, 'test' FROM {REF}.contracts WHERE contract_key = %s", (key,))
    with pytest.raises(psycopg.errors.ExclusionViolation), db.connect() as conn:
        conn.execute(
            f"INSERT INTO {REF}.contracts (contract_key, valid_from, valid_to, sec_type, symbol, trading_class, "
            f"exchange, currency, multiplier, tick_size, expiry, last_trading_day, timezone, settlement_type, "
            f"deliverable, origin) SELECT contract_key, '2026-12-05', expiry, sec_type, symbol, trading_class, "
            f"exchange, currency, multiplier, tick_size, expiry, last_trading_day, timezone, settlement_type, "
            f"deliverable, 'test' FROM {REF}.contracts WHERE contract_key = %s AND valid_from = '2026-12-10'", (key,))


def test_a_class_added_later_is_dated_from_its_first_snapshot(db, monkeypatch):
    """#130: SPXO's contracts were in the chains for a month before its terms
    were known here. A routine run dates them from then, expired ones too, and
    reads the other classes over its window only."""
    first, later, now = (datetime.date(2026, 11, 27), datetime.date(2026, 12, 8), datetime.date(2026, 12, 9))
    chain = _Chain()
    db.ensure_table(chain.table, chain.write_mode, companions=chain.ensure_companions)
    old = _chain_rows(first, "SPXO", (7000.0,)).assign(expiry=datetime.date(2026, 12, 2))
    spxo = _chain_rows(first, "SPXO", (6000.0,)).assign(expiry=datetime.date(2027, 1, 20))
    db.write(chain.table, pd.concat([old, spxo, _chain_rows(first, "SPXW", (6000.0, 6100.0))]), chain.write_mode)
    db.write(chain.table, pd.concat([spxo.assign(date=later), _chain_rows(later, "SPXW", (6000.0,))]), chain.write_mode)

    with monkeypatch.context() as before:
        before.delitem(derivative_contracts.PRODUCTS, "SPXO")
        run_source(db, _Contracts(), Window.everything())
    with db.connect() as conn:
        conn.execute(f"DELETE FROM {REF}.contracts WHERE contract_key LIKE '%%SPXW%%:6100'")
    run_source(db, _Contracts(), Window(start=later, end=now))
    with db.connect() as conn:
        rows = conn.execute(f"SELECT DISTINCT trading_class, expiry, valid_from, settlement_time, last_trading_day "
                            f"FROM {REF}.contracts WHERE sec_type = 'OPT' ORDER BY 1, 2").fetchall()
        assert conn.execute(f"SELECT count(*) FROM {REF}.contracts WHERE contract_key LIKE '%%:6100'").fetchone()[0] == 0
    assert rows == [
        ("SPXO", datetime.date(2026, 12, 2), first, "am", datetime.date(2026, 12, 1)),
        ("SPXO", datetime.date(2027, 1, 20), first, "am", datetime.date(2027, 1, 19)),
        ("SPXW", datetime.date(2026, 12, 18), first, "pm", datetime.date(2026, 12, 18)),
    ]


def test_an_overlapping_contract_fails_the_run(db):
    contracts = _Contracts()
    run_source(db, contracts, Window.everything())
    with db.connect() as conn:
        conn.execute(f"DELETE FROM {REF}.contracts WHERE contract_key = 'FUT:CME:ES:USD:20261218'")
        conn.execute(
            f"INSERT INTO {REF}.contracts (contract_key, valid_from, valid_to, sec_type, symbol, trading_class, "
            f"exchange, currency, multiplier, tick_size, expiry, last_trading_day, timezone, settlement_type, "
            f"deliverable, origin) VALUES ('FUT:CME:ES:USD:20261218', '2025-01-01', '2026-12-18', 'FUT', 'ES', "
            f"'ES', 'CME', 'USD', 50, 0.25, '2026-12-18', '2026-12-18', 'America/Chicago', 'cash', 'x', 'test')")
    # The stored key is not repeated: a full run reads every key.
    assert run_source(db, contracts, Window.everything()) == 0
    with db.connect() as conn:
        conn.execute(f"DELETE FROM {REF}.contracts WHERE contract_key = 'FUT:CME:ES:USD:20261218'")
        conn.execute(
            f"INSERT INTO {REF}.contracts (contract_key, valid_from, valid_to, sec_type, symbol, trading_class, "
            f"exchange, currency, multiplier, tick_size, expiry, last_trading_day, timezone, settlement_type, "
            f"deliverable, origin) VALUES ('FUT:CME:ES:USD:20261218', '2026-01-01', NULL, 'FUT', 'ES', "
            f"'ES', 'CME', 'USD', 50, 0.25, '2026-12-18', '2026-12-18', 'America/Chicago', 'cash', 'x', 'test')")

    class Forgetful(_Contracts):
        def _stored_versions(self, conn, start):
            return {}

    with pytest.raises(RuntimeError, match="overlap"):
        run_source(db, Forgetful(), Window.everything())


def test_an_adjusted_root_without_a_memo_fails_the_run_after_the_write(db):
    chain = _Chain()
    db.ensure_table(chain.table, chain.write_mode, companions=chain.ensure_companions)
    day = datetime.date(2026, 12, 1)
    db.write(chain.table, pd.concat([_chain_rows(day), _chain_rows(day, root="SPXW1", strikes=(6000.0,))]),
             chain.write_mode)
    with pytest.raises(RuntimeError, match="SPXW1"):
        run_source(db, _Contracts(), Window.everything())
    with db.connect() as conn:
        classes = dict(conn.execute(f"SELECT trading_class, count(*) FROM {REF}.contracts GROUP BY 1").fetchall())
    assert classes["SPXW"] == 4 and "SPXW1" not in classes


def _aapl(day, strikes):
    return _chain_rows(day, root="AAPL", strikes=strikes).assign(
        ticker="AAPL", expiry=datetime.date(2027, 1, 15), option_type="call").drop_duplicates(["strike"])


def _store_split(db, ratio, day=datetime.date(2026, 12, 7)):
    with db.connect() as conn:
        conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{REF}"')
        conn.execute(f"CREATE TABLE IF NOT EXISTS {REF}.splits (ticker TEXT, date DATE, ratio DOUBLE PRECISION)")
        conn.execute(f"INSERT INTO {REF}.splits VALUES ('AAPL', %s, %s), ('OTHER', %s, 3)", (day, ratio, day))


def _aapl_versions(db):
    with db.connect() as conn:
        return {(float(k), f.day, t.isoformat()) for k, f, t in conn.execute(
            f"SELECT strike, valid_from, valid_to FROM {REF}.contracts WHERE trading_class = 'AAPL'")}


@pytest.mark.parametrize("known", ["before the first run", "after the old strikes were stored", "days late"])
def test_a_split_that_keeps_the_root_closes_the_old_strikes(db, known):
    """#61: a 4-for-1 split on Monday 7. The old 100, 200 and 400 no longer
    exist from it; the new 100 (the old 400) has the old 100's key. Whenever
    the split is learnt, the table is the same."""
    chain = _Chain()
    db.ensure_table(chain.table, chain.write_mode, companions=chain.ensure_companions)
    for day in (3, 4):
        db.write(chain.table, _aapl(datetime.date(2026, 12, day), (100.0, 200.0, 400.0)), chain.write_mode)
    contracts = _Contracts()
    if known != "before the first run":
        run_source(db, contracts, Window.everything())
        assert _aapl_versions(db) == {(k, 3, "2027-01-15") for k in (100.0, 200.0, 400.0)}
    for day in (7, 8, 17):
        db.write(chain.table, _aapl(datetime.date(2026, 12, day), (25.0, 50.0, 100.0)), chain.write_mode)
    if known == "days late":
        # The new strikes are first taken for contracts of the old class.
        run_source(db, contracts, Window(start=datetime.date(2026, 12, 5), end=datetime.date(2026, 12, 8)))
        assert (400.0, 3, "2027-01-15") in _aapl_versions(db)
    _store_split(db, 4.0)
    start = datetime.date(2026, 12, 15) if known == "days late" else datetime.date(2026, 12, 2)
    run_source(db, contracts, Window(start=start, end=datetime.date(2026, 12, 18)))
    expected = {(k, 3, "2026-12-06") for k in (100.0, 200.0, 400.0)} | {
        (k, 7, "2027-01-15") for k in (25.0, 50.0, 100.0)}
    assert _aapl_versions(db) == expected
    # Again, and in full: nothing changes.
    assert run_source(db, contracts, Window(start=datetime.date(2026, 12, 2), end=datetime.date(2026, 12, 18))) == 0
    assert run_source(db, contracts, Window.everything()) == 0
    assert _aapl_versions(db) == expected


def test_a_split_that_changes_the_deliverable_closes_and_fails_the_run(db):
    chain = _Chain()
    db.ensure_table(chain.table, chain.write_mode, companions=chain.ensure_companions)
    db.write(chain.table, _aapl(datetime.date(2026, 12, 3), (100.0,)), chain.write_mode)
    db.write(chain.table, _aapl(datetime.date(2026, 12, 8), (70.0,)), chain.write_mode)
    _store_split(db, 1.5)
    with pytest.raises(RuntimeError, match="AAPL 2026-12-07"):
        run_source(db, _Contracts(), Window(start=datetime.date(2026, 12, 2), end=datetime.date(2026, 12, 8)))
    assert _aapl_versions(db) == {(100.0, 3, "2026-12-06"), (70.0, 8, "2027-01-15")}
    # Out of the window, the run passes again: reported when it happens.
    run_source(db, _Contracts(), Window(start=datetime.date(2026, 12, 9), end=datetime.date(2026, 12, 10)))


def test_a_class_added_later_has_its_old_splits_checked(db):
    """#130: read from its first snapshot, a class is checked from there too:
    a 3-for-2 split before the window changed the deliverable."""
    chain, now = _Chain(), datetime.date(2026, 12, 9)
    db.ensure_table(chain.table, chain.write_mode, companions=chain.ensure_companions)
    db.write(chain.table, _chain_rows(now, "AAPL", (200.0,)).assign(ticker="AAPL"), chain.write_mode)
    with db.connect() as conn:
        conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{REF}"')
        conn.execute(f"CREATE TABLE {REF}.splits (ticker TEXT, date DATE, ratio DOUBLE PRECISION)")
        conn.execute(f"INSERT INTO {REF}.splits VALUES ('AAPL', '2026-11-10', 1.5)")
    with pytest.raises(RuntimeError, match="AAPL 2026-11-10"):
        run_source(db, _Contracts(), Window(start=now, end=now))
    run_source(db, _Contracts(), Window(start=now, end=now))  # stored: the window's splits only


def test_calendar_coverage_is_written_with_the_sessions(db):
    calendars = _Calendars()
    run_source(db, calendars, Window.recent(0))
    with db.connect() as conn:
        coverage = dict(conn.execute(f"SELECT exchange, first_day FROM {REF}.calendar_coverage").fetchall())
        assert set(coverage) == {"NYSE", "NASDAQ", "CBOE", "CME"}
        early = conn.execute(
            f"SELECT early_close, close_at FROM {REF}.exchange_sessions WHERE exchange = 'NYSE' AND day = '2026-11-27'"
        ).fetchone()
        assert early == (True, datetime.datetime(2026, 11, 27, 18, 0, tzinfo=datetime.timezone.utc))
        assert conn.execute(
            f"SELECT count(*) FROM {REF}.exchange_sessions WHERE day = '2026-11-26' AND exchange <> 'CME'"
        ).fetchone()[0] == 0


class _Settlements(Source):
    name = "test-settlements"
    table = TableSpec(REF, "settlements", (Column("date", "DATE", nullable=False), Column("root", "TEXT", nullable=False)),
                      primary_key=("date", "root"))
    coverage = (Dataset("cme_settlements_es", where=(("root", "ES"),)), Dataset("test-settlements"))

    def fetch(self, window):
        return pd.DataFrame()


class _Missing(_Settlements):
    name = "test-missing"
    table = dataclasses.replace(_Settlements.table, name="missing")
    coverage = None


class _Coverage(dataset_coverage.DatasetCoverage):
    table = dataclasses.replace(dataset_coverage.DatasetCoverage.table, schema=REF)


def test_dataset_coverage(db, monkeypatch):
    settlements = _Settlements()
    db.ensure_table(settlements.table)
    db.write(settlements.table, pd.DataFrame({
        "date": [datetime.date(2026, 12, 9), datetime.date(2026, 12, 10)], "root": ["ES", "NQ"]}))
    import data_ingest.registry as registry
    monkeypatch.setattr(registry, "all_sources", lambda: [settlements, _Missing()])
    run_source(db, _Coverage(), Window.recent(0))
    with db.connect() as conn:
        got = {r[0]: r[1:] for r in conn.execute(f"SELECT dataset, last_day, filter FROM {REF}.dataset_coverage")}
    assert got == {
        "cme_settlements_es": (datetime.date(2026, 12, 9), "root = ES"),
        "test-settlements": (datetime.date(2026, 12, 10), None),
        "test-missing": (None, None),
    }
