"""scripts/check_strike_grid.py against a real Postgres: the SQL rule is the
Python one, and the scan finds the sessions with impossible strikes (#124)."""

import dataclasses
import importlib.util
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import psycopg
import pytest
from synthetic_history import theta_line, write_theta

from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.options import strikes
from data_ingest.sources import _chain_history as history
from data_ingest.sources.chain_history_thetadata import ChainHistoryThetaData

pytestmark = pytest.mark.postgres

SCHEMA = "test_strike_grid"
_spec = importlib.util.spec_from_file_location(
    "check_strike_grid", Path(__file__).resolve().parents[2] / "scripts" / "check_strike_grid.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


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


def test_the_sql_rule_is_the_python_one(db):
    values = [0.0, -5.0, 0.0005, 0.001, 1.167, 63.63, 180.80, 180.8001, 500.25, 500.5, 501.0, 5001.0, 5002.5, 5005.0,
              99_995.0, 100_000.0, 1_265_091.25, float("nan"), float("inf")]
    rows = [(root, k) for root in ("SPX", "SPXW", "SPXO", "SPX/SPXW", "XSP", "SPY", "SPXC", "NVDA") for k in values]
    with db.connect() as conn:
        found = conn.execute(
            psycopg.sql.SQL("SELECT {} FROM unnest(%s::text[], %s::float8[]) WITH ORDINALITY AS t(root, strike, i) "
                            "ORDER BY i").format(check.off_grid_sql()),
            ([r for r, _ in rows], [k for _, k in rows])).fetchall()
    expected = strikes.off_grid_rows(pd.DataFrame(rows, columns=["root", "strike"]))
    assert np.array_equal([r[0] for r in found], expected)
    assert expected.any() and not expected.all()


def test_the_scan_finds_the_session_and_its_file(db, tmp_path, monkeypatch):
    monkeypatch.setenv("OPTION_STORE", "both")
    monkeypatch.setenv("PARQUET_DIR", str(tmp_path / "files"))
    raw = tmp_path / "raw"
    for day, spxw in (("2024-07-08", [5500, 5505]), ("2024-07-09", [5500, 180.80, 1265091.25])):
        write_theta(raw / "SPX" / f"{day}.csv.gz", [theta_line("SPX", "2024-07-19", 5500, "PUT", day=day)])
        write_theta(raw / "SPXW" / f"{day}.csv.gz", [theta_line("SPXW", "2024-07-19", k, "PUT", day=day) for k in spxw])
    write_theta(raw / "SPY" / "2024-07-09.csv.gz",
                [theta_line("SPY", "2024-07-19", k, "CALL", day="2024-07-09") for k in (550, 550.5, 551.25)])
    run_source(db, _TestLoader(tmp_path), Window.everything())

    with db.connect() as conn:
        found = check.scan(conn, f"{SCHEMA}.chain_history", has=(True, False))
        assert len(check.scan(conn, f"{SCHEMA}.chain_history", ["SPY"], date(2024, 7, 9), date(2024, 7, 9),
                              has=(True, False))) == 1
        monkeypatch.setenv("OPTION_STORE", "files")
        conn.execute(f"DROP TABLE {SCHEMA}.chain_history")
        in_files = check.scan(conn, f"{SCHEMA}.chain_history", has=(True, False))
        pd.testing.assert_frame_equal(in_files, found, check_dtype=False)
    bad = found[found["off"] > 0]
    assert [(r.source, r.ticker, r.date, r.rows, r.off, r.low, r.high) for r in bad.itertuples()] == [
        ("thetadata", "^SPX", date(2024, 7, 9), 4, 2, 180.80, 1265091.25)]
    text = check.report("options.chain_history", found, flags=False)
    assert "| thetadata | ^SPX | 2024-07-09 | 4 | 2 | 180.800 | 1,265,091.250 |" in text
    # SPY's 551.25 is measured, not called an error.
    assert "| thetadata | SPY | 1 | 3 | 0 | 0 |" in text and "| thetadata | SPY | 2024 | 1 | 1 |" in text
    files = check.in_files(bad, {"thetadata": lambda: _TestLoader(tmp_path)})
    assert "| thetadata | ^SPX | 2024-07-09 | 2 | 2 | 4 |" in files
