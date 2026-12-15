"""The option chain history loaders against a real Postgres: a load is
registered with its rows, a second run skips what is loaded, and a changed
file replaces its day whole."""

import dataclasses
import datetime

import psycopg
import pytest

from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.sources import _chain_history as history
from data_ingest.sources.chain_history_thetadata import ChainHistoryThetaData
from synthetic_history import theta_line, write_theta

pytestmark = pytest.mark.postgres

SCHEMA = "test_chain_history"


class _TestLoader(ChainHistoryThetaData):
    table = dataclasses.replace(history.TABLE, schema=SCHEMA)


@pytest.fixture
def db():
    try:
        with psycopg.connect(dsn(), connect_timeout=3):
            pass
    except Exception as exc:
        pytest.skip(f"No Postgres reachable at {dsn()}: {exc}")
    database = Database(dsn())
    with database.connect() as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE')
    yield database
    with database.connect() as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE')


def _loads(db):
    with db.connect() as conn:
        return conn.execute(
            f"SELECT date, ticker, row_count, origin FROM {SCHEMA}.chain_history_loads ORDER BY 1, 2").fetchall()


def test_load_skip_and_replace(db, tmp_path):
    raw = tmp_path / "raw"
    write_theta(raw / "SPX" / "2026-04-14.csv.gz", [theta_line("SPX", "2026-04-17", 7000, "PUT")])
    write_theta(raw / "SPXW" / "2026-04-14.csv.gz",
                [theta_line("SPXW", "2026-04-17", 7000, "PUT"), theta_line("SPXW", "2026-04-17", 7000, "CALL")])
    write_theta(raw / "SPY" / "2026-04-15.csv.gz", [theta_line("SPY", "2026-04-17", 500, "CALL", day="2026-04-15")])
    loader = _TestLoader(tmp_path)

    assert run_source(db, loader, Window.everything()) == 4
    loads = _loads(db)
    assert [(d, t, n) for d, t, n, _ in loads] == [
        (datetime.date(2026, 4, 14), "^SPX", 3), (datetime.date(2026, 4, 15), "SPY", 1)]

    # Nothing changed: nothing read, nothing written.
    assert run_source(db, loader, Window.everything()) == 0

    # SPXW's file changes: the ^SPX day is replaced whole, SPY untouched.
    write_theta(raw / "SPXW" / "2026-04-14.csv.gz", [theta_line("SPXW", "2026-04-17", 7100, "PUT")])
    assert run_source(db, loader, Window.everything()) == 2
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT root, strike FROM {SCHEMA}.chain_history WHERE ticker = '^SPX' ORDER BY 1, 2").fetchall()
        assert rows == [("SPX", 7000.0), ("SPXW", 7100.0)]
        assert conn.execute(
            f"SELECT count(*) FROM {SCHEMA}.chain_history WHERE source = 'thetadata'").fetchone()[0] == 3
    assert [n for _, _, n, _ in _loads(db)] == [2, 1]
    assert loader.stored_rows(db) == 3


def test_stored_rows_without_a_registry_is_unknown(db, tmp_path):
    assert _TestLoader(tmp_path).stored_rows(db) is None
