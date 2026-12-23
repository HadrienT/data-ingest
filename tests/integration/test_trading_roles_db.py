"""scripts/refdata_roles.sql then scripts/trading_roles.sql, against a real
Postgres: what a login of `trading_reader` can read, and what it cannot (#65).

Roles belong to the whole server, not to a schema: everything happens in one
transaction, rolled back at the end, so nothing is left behind."""

from pathlib import Path

import psycopg
import pytest
from psycopg import errors, sql

from data_ingest.config import dsn

pytestmark = pytest.mark.postgres

SCRIPTS = Path(__file__).parents[2] / "scripts"
LOGIN = "test_quant_trading"
READ = [
    ("prices", "index_futures_daily"),
    ("options", "chain_iv_loads"),
    ("options", "chain_iv_expiries"),
    ("options", "chain_iv_dividends"),
    ("options", "chain_iv"),
    ("refdata", "test_contracts"),
]
CLOSED = [("prices", "test_other"), ("options", "test_other")]


@pytest.fixture
def conn():
    try:
        connection = psycopg.connect(dsn(), connect_timeout=3)
    except Exception as exc:
        pytest.skip(f"No Postgres reachable at {dsn()}: {exc}")
    try:
        for schema, table in READ + CLOSED:
            connection.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))
            connection.execute(
                sql.SQL("CREATE TABLE IF NOT EXISTS {} (date DATE)").format(sql.Identifier(schema, table))
            )
        for _ in range(2):  # both scripts are safe to run again
            for script in ("refdata_roles.sql", "trading_roles.sql"):
                connection.execute((SCRIPTS / script).read_text())
        # Created after the scripts: open in refdata (default privileges), closed elsewhere.
        connection.execute("CREATE TABLE refdata.test_later (date DATE)")
        connection.execute("CREATE TABLE prices.test_later (date DATE)")
        connection.execute("CREATE TABLE options.test_later (date DATE)")
        connection.execute(sql.SQL("CREATE ROLE {} LOGIN IN ROLE trading_reader").format(sql.Identifier(LOGIN)))
        connection.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(LOGIN)))
        yield connection
    finally:
        connection.rollback()
        connection.close()


@pytest.mark.parametrize("schema, table", READ + [("refdata", "test_later")])
def test_the_login_reads_the_table(conn, schema, table):
    conn.execute(sql.SQL("SELECT * FROM {} LIMIT 0").format(sql.Identifier(schema, table)))


@pytest.mark.parametrize("schema, table", CLOSED + [("prices", "test_later"), ("options", "test_later")])
def test_every_other_table_is_closed(conn, schema, table):
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute(sql.SQL("SELECT * FROM {} LIMIT 0").format(sql.Identifier(schema, table)))


@pytest.mark.parametrize("schema, table", READ)
@pytest.mark.parametrize(
    "statement",
    ["DELETE FROM {}", "INSERT INTO {} (date) VALUES ('2026-01-02')", "UPDATE {} SET date = NULL", "TRUNCATE {}"],
)
def test_the_login_writes_nowhere(conn, schema, table, statement):
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute(sql.SQL(statement).format(sql.Identifier(schema, table)))


@pytest.mark.parametrize("schema", ["prices", "options", "refdata"])
def test_the_login_creates_nothing(conn, schema):
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute(sql.SQL("CREATE TABLE {} (date DATE)").format(sql.Identifier(schema, "test_own")))
