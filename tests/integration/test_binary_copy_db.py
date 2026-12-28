"""The rows `core.binary_copy` sends are those psycopg sends (core/binary_copy.py)."""

from datetime import date

import numpy as np
import pandas as pd
import psycopg
import pytest
from psycopg import sql

from data_ingest.config import dsn
from data_ingest.core import binary_copy
from data_ingest.core.spec import Column

pytestmark = pytest.mark.postgres

COLUMNS = (
    Column("name", "TEXT", nullable=False),
    Column("note", "TEXT"),
    Column("day", "DATE"),
    Column("value", "DOUBLE PRECISION"),
    Column("level", "DOUBLE PRECISION", nullable=False),
    Column("flags", "INTEGER"),
)
ROWS = [
    ("^SPX", "SPX/SPXW", date(2026, 12, 28), 0.1 + 0.2, 5e-324, 1024),
    ("é", None, None, None, -0.0, None),
    ("", "a longer text than the others", date(1999, 12, 31), 1e300, 1 / 3, -2**31 + 1),
    ("SPY", "", date(2000, 1, 1), -7.0, float("inf"), 0),
]


@pytest.fixture
def conn():
    try:
        connection = psycopg.connect(dsn(), connect_timeout=3)
    except Exception as exc:
        pytest.skip(f"No Postgres reachable at {dsn()}: {exc}")
    with connection:
        body = ", ".join(c.ddl() for c in COLUMNS)
        connection.execute(f"CREATE TEMP TABLE ours ({body})")
        connection.execute(f"CREATE TEMP TABLE theirs ({body})")
        yield connection


def frame(rows):
    return pd.DataFrame(rows, columns=[c.name for c in COLUMNS])


def test_the_rows_are_those_psycopg_writes(conn):
    with conn.cursor() as cur:
        assert binary_copy.write(cur, sql.Identifier("ours"), COLUMNS, frame(ROWS)) == len(ROWS)
        cur.executemany("INSERT INTO theirs VALUES (%s, %s, %s, %s, %s, %s)", ROWS)
    assert conn.execute("SELECT ours::text FROM ours").fetchall() == conn.execute("SELECT theirs::text FROM theirs").fetchall()


def test_a_missing_number_is_null_only_where_the_column_takes_one(conn):
    with conn.cursor() as cur:
        binary_copy.write(cur, sql.Identifier("ours"), COLUMNS, frame([("a", None, None, np.nan, np.nan, 1)]))
    assert conn.execute("SELECT value IS NULL, level = 'NaN' FROM ours").fetchone() == (True, True)


def test_a_missing_key_is_refused(conn):
    with conn.cursor() as cur, pytest.raises(psycopg.errors.NotNullViolation):
        binary_copy.write(cur, sql.Identifier("ours"), COLUMNS, frame([(None, None, None, 1.0, 1.0, 1)]))


@pytest.mark.parametrize("flags", [2**31, 0.5])
def test_what_is_not_an_integer_of_the_column_is_refused(flags):
    with pytest.raises(ValueError, match="flags"):
        binary_copy.encode(COLUMNS, frame([("a", None, None, 1.0, 1.0, flags)]))


def test_no_row_is_an_empty_copy(conn):
    with conn.cursor() as cur:
        assert binary_copy.write(cur, sql.Identifier("ours"), COLUMNS, frame([])) == 0
