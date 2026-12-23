"""capture-catalogue against a real Postgres: the table created before
`seconds_without_data` existed gets the column, a day without a count stays
unknown, and the rows are written even when the run fails because a pair is
silent (#119)."""

import dataclasses
import json

import psycopg
import pytest

from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.sources import capture_catalogue

pytestmark = pytest.mark.postgres

SCHEMA = "test_capture_files"
SIDECAR = {
    "kind": "l3", "venue": "bitstamp", "pair": "btcusd", "price_decimals": 2, "qty_decimals": 8, "events": 4,
    "first_ts_recv": 1_791_763_000_000_000_000, "last_ts_recv": 1_791_764_000_000_000_000, "closed": True,
    "quality": {"gaps": 1},
}
COUNT = {"last_ts": 1_791_849_599_000_000_000, "seconds_without_data": 12657.354,
         "counted_to": 1_791_849_600_000_000_000}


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


def test_an_older_table_gets_the_column_and_a_silent_pair_fails_the_run_after_writing(db, tmp_path, monkeypatch):
    monkeypatch.setattr(capture_catalogue, "CAPTURE_DIR", tmp_path)
    folder = tmp_path / "bitstamp" / "btcusd"
    folder.mkdir(parents=True)
    (folder / "btcusd-2026-10-11.json").write_text(json.dumps({"day": "2026-10-11", **SIDECAR}))
    (folder / "btcusd-2026-10-12.json").write_text(json.dumps({"day": "2026-10-12", **SIDECAR, **COUNT}))

    source = capture_catalogue.CaptureCatalogue()
    source.table = dataclasses.replace(source.table, schema=SCHEMA)
    older = dataclasses.replace(source.table, columns=source.table.columns[:-1])
    db.ensure_table(older)
    with db.connect() as conn:
        conn.execute(f'INSERT INTO "{SCHEMA}".capture_files (venue, pair, date, kind, price_decimals, qty_decimals, '
                     "events, gaps, disconnections, chain_breaks, checkpoints_ok, checkpoints_failed, crossed_book, "
                     "defects, closed) VALUES ('bitstamp', 'btcusd', '2026-10-10', 'l3', 2, 8, 1, 0, 0, 0, 0, 0, 0, 0, true)")

    def rows():
        with db.connect() as conn:
            return conn.execute(f'SELECT date::text, seconds_without_data FROM "{SCHEMA}".capture_files '
                                "ORDER BY date").fetchall()

    # The recording is of fixed past days: silent by construction.
    with pytest.raises(capture_catalogue.CaptureSilent):
        run_source(db, source, Window.recent(1))
    # A row whose sidecar is gone, a sidecar without a count, one with it.
    assert rows() == [("2026-10-10", None), ("2026-10-11", None), ("2026-10-12", 12657.354)]

    monkeypatch.setattr(capture_catalogue, "feed_health", lambda root, pair, now: (True, ""))
    assert run_source(db, source, Window.recent(1)) == 2
    assert len(rows()) == 3
