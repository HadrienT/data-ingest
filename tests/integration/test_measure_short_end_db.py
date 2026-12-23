"""scripts/measure_short_end.py reads the market database: its connection must
refuse a write, whatever the rights of the account."""

import importlib.util
from pathlib import Path

import psycopg
import pytest

from data_ingest.config import dsn

pytestmark = pytest.mark.postgres

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "measure_short_end.py"
_spec = importlib.util.spec_from_file_location("measure_short_end", _PATH)
study = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(study)


@pytest.fixture
def db():
    try:
        with psycopg.connect(dsn(), connect_timeout=3):
            pass
    except Exception as exc:
        pytest.skip(f"No Postgres reachable at {dsn()}: {exc}")


def test_the_reader_reads_and_refuses_a_write(db):
    assert study.database("SELECT 1 AS one")["one"].tolist() == [1]
    # A temporary table: nothing is left behind even if it were accepted.
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        study.database("CREATE TEMP TABLE test_measure_short_end (a INT)")
