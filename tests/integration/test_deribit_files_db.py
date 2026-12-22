"""deribit-files against a real Postgres: a day's row follows its files, and
the rows are written even when the run fails because a recorder is late."""

import dataclasses
from datetime import date

import psycopg
import pytest

from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.deribit.boards import SLOT_MS, BoardStore, board_table
from data_ingest.deribit.files import day_start_ms
from data_ingest.sources import deribit_files
from data_ingest.sources.dataset_coverage import last_day

pytestmark = pytest.mark.postgres

SCHEMA = "test_deribit_files"
DAY = date(2026, 12, 22)


@pytest.fixture
def db():
    try:
        with psycopg.connect(dsn(), connect_timeout=3):
            pass
    except Exception as exc:
        pytest.skip(f"No Postgres reachable at {dsn()}: {exc}")
    database = Database(dsn())

    def drop():
        with database.connect() as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE')

    drop()
    yield database
    drop()


def test_a_day_is_described_then_updated(db, tmp_path, monkeypatch):
    monkeypatch.setattr(deribit_files, "DERIBIT_DIR", tmp_path)
    source = deribit_files.DeribitFiles()
    source.table = dataclasses.replace(source.table, schema=SCHEMA)
    store, start = BoardStore(tmp_path), day_start_ms(DAY)
    ticker = {"instrument_name": "BTC-8JAN27-55000-P", "timestamp": start}

    def record(slot):
        store.add(slot, board_table(slot, [ticker], 1))
        store.describe(DAY, slot)
        # The recording is of a fixed past day: late by construction.
        with pytest.raises(deribit_files.RecorderLate):
            run_source(db, source, Window.recent(1))

    def row():
        with db.connect() as conn:
            return conn.execute(f'SELECT expected, taken, missing, missing_detail, path, closed, first_ts '
                                f'FROM "{SCHEMA}".deribit_files').fetchall()

    record(start)
    assert row() == [(1, 1, 0, None, None, False, None)]
    record(start + 2 * SLOT_MS)
    assert row() == [(3, 2, 1, '[["0005", "recorder not running"]]', None, False, None)]
    store.close_days(date(2026, 12, 23))
    monkeypatch.setattr(deribit_files, "health", lambda root, now: {})
    run_source(db, source, Window.recent(1))
    assert row()[0][:2] == (288, 2) and row()[0][4:6] == ("boards/btc/btc-2026-12-22.parquet", True)

    with db.connect() as conn:
        boards, trades = source.datasets()
        assert (last_day(conn, source, boards), last_day(conn, source, trades)) == (DAY, None)
