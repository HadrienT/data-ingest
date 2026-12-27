"""dtcc-cds-trades against a real Postgres, on recorded rows: a dry run writes
nothing, a run stores what the parser gave, and running it again changes
nothing."""

import dataclasses
import sys
from datetime import date
from pathlib import Path

import psycopg
import pytest

from data_ingest import cli
from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.sources import _dtcc_common as dtcc
from data_ingest.sources.dtcc_cds_trades import DtccCdsTrades

sys.path.insert(0, str(Path(__file__).parents[1] / "unit"))
from test_dtcc_cds_trades import DAY, records  # noqa: E402

pytestmark = pytest.mark.postgres

SCHEMA = "test_dtcc_cds_trades"
RANGE = ["--since", str(DAY), "--until", "2026-12-15"]


class _Trades(DtccCdsTrades):
    table = dataclasses.replace(DtccCdsTrades.table, schema=SCHEMA)


@pytest.fixture
def db(monkeypatch):
    try:
        with psycopg.connect(dsn(), connect_timeout=3):
            pass
    except Exception as exc:
        pytest.skip(f"No Postgres reachable at {dsn()}: {exc}")
    database = Database(dsn())
    monkeypatch.setattr(dtcc, "fetch_day", lambda day, asset_class: records() if day == DAY else None)
    monkeypatch.setattr(cli, "get_source", lambda name: _Trades())
    with database.connect() as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE')
    yield database
    with database.connect() as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE')


def _run(*argv):
    return cli.main(["run", "dtcc-cds-trades", *RANGE, *argv])


def _stored(db):
    with db.connect() as conn:
        return conn.execute(f'SELECT * FROM "{SCHEMA}".dtcc_cds_trades ORDER BY dissemination_id').fetchall()


def test_a_dry_run_says_what_it_would_write_and_creates_nothing(db, capsys):
    assert _run("--dry-run") == 0
    said = capsys.readouterr().out
    assert "2 day(s) read: 1 with a file, 1 without" in said
    assert "8 message(s) for test_dtcc_cds_trades.dtcc_cds_trades, 0 of them already stored" in said
    assert ("6 new trades: 1 with a spread and an upfront, 2 with a spread only, 2 with an upfront only, "
            "1 with neither") in said
    with db.connect() as conn:
        assert conn.execute("SELECT to_regnamespace(%s)", (SCHEMA,)).fetchone()[0] is None


def test_a_run_stores_the_rows_and_a_second_one_changes_nothing(db, capsys):
    assert _run() == 0
    first = _stored(db)
    assert len(first) == 8
    row = dict(zip(_Trades.table.column_names, next(r for r in first if r[0] == "6892519867000000201")))
    assert (row["red_entity"], row["maturity"], row["spread"], row["upfront"]) == (
        "3B955H", date(2031, 12, 20), 0.00695, 79026.0)
    assert row["coupon"] is None and row["package"] is False

    assert _run() == 0 and _stored(db) == first
    capsys.readouterr()
    assert _run("--dry-run") == 0
    assert "8 of them already stored" in capsys.readouterr().out
    assert _stored(db) == first
