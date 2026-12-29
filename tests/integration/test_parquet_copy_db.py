"""The Parquet copy of the option history, on a small made-up history: what it
holds is what Postgres holds, a second run writes nothing, and whatever is not
right is reported and never replaces a good file."""

import os
from datetime import date
from pathlib import Path

import psycopg
import pyarrow.parquet as pq
import pytest

from data_ingest.cli import main
from data_ingest.config import dsn
from data_ingest.options import parquet_copy as copying

pytestmark = pytest.mark.postgres

SCHEMA = "test_parquet_copy"
JULY, AUGUST = [date(2025, 7, 30), date(2025, 7, 31)], [date(2025, 8, 1)]


@pytest.fixture
def db(monkeypatch):
    try:
        conn = psycopg.connect(dsn(), connect_timeout=3, autocommit=True)
    except psycopg.OperationalError:
        pytest.skip("no reachable Postgres")
    monkeypatch.setattr(copying, "SCHEMA", SCHEMA)
    conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    conn.execute(f"CREATE SCHEMA {SCHEMA}")
    for table in copying.TABLES:
        conn.execute(
            f"CREATE TABLE {SCHEMA}.{table} (source text NOT NULL, date date NOT NULL, ticker text NOT NULL, "
            "expiry date NOT NULL, root text NOT NULL, option_type text NOT NULL, strike double precision NOT NULL, "
            "bid double precision, bid_size integer, volume bigint, quote_time timestamptz)")
        conn.execute(f"CREATE TABLE {SCHEMA}.{table}_loads (source text, date date, ticker text, row_count integer, "
                     "loaded_at timestamptz NOT NULL DEFAULT clock_timestamp(), PRIMARY KEY (source, date, ticker))")
        for day in JULY + AUGUST:
            for ticker in ("^SPX", "SPY"):
                store(conn, table, day, ticker)
    yield conn
    conn.execute(f"DROP SCHEMA {SCHEMA} CASCADE")
    conn.close()


def store(conn, table, day, ticker, rows=6, bid="0.1::float8 + i / 3.0::float8"):
    """A session as a load writes it: its rows replaced, its registry row too."""
    conn.execute(f"DELETE FROM {SCHEMA}.{table} WHERE date = %s AND ticker = %s", (day, ticker))
    conn.execute(
        f"INSERT INTO {SCHEMA}.{table} SELECT 'optionsdx', %s, %s, %s::date + 30, 'R', "
        f"CASE WHEN i %% 2 = 0 THEN 'call' ELSE 'put' END, 100 + i, CASE WHEN i = 1 THEN NULL WHEN i = 2 THEN 'NaN' ELSE {bid} END, "
        "i, NULL, %s::date + interval '21:24:03.613457' FROM generate_series(1, %s) i", (day, ticker, day, day, rows))
    conn.execute(
        f"INSERT INTO {SCHEMA}.{table}_loads (source, date, ticker, row_count) VALUES ('optionsdx', %s, %s, %s) "
        "ON CONFLICT (source, date, ticker) DO UPDATE SET row_count = EXCLUDED.row_count, loaded_at = clock_timestamp()",
        (day, ticker, rows))


def run(command, root, *more):
    parser = copying.argparse.ArgumentParser()
    copying.add_arguments(parser)
    args = parser.parse_args([command, str(root), "--min-free-gb", "0", "--min-memory-gb", "0", *more])
    return copying.run(args, dsn())


def spx(root, month="2025-07", table="chain_history"):
    return root / table / "optionsdx" / "^SPX" / f"{month}.parquet"


def stamps(root):
    return {p: p.stat().st_mtime_ns for p in root.rglob("*.parquet")}


def test_the_copy_is_postgres_and_a_second_run_writes_nothing(db, tmp_path):
    assert run("copy", tmp_path) == 0
    assert run("verify", tmp_path) == 0
    before = stamps(tmp_path)
    assert len(before) == 2 * 2 * 2  # tables, tickers, months
    stored = pq.read_table(spx(tmp_path), partitioning=None)
    sent = db.execute(f"SELECT * FROM {SCHEMA}.chain_history WHERE ticker = '^SPX' AND date < '2025-08-01' "
                      "ORDER BY date, expiry, root, option_type, strike").fetchall()
    assert repr([tuple(r.values()) for r in stored.to_pylist()][0][:7]) == repr(sent[0][:7])
    assert stored["bid"].null_count == 2
    assert [r["quote_time"] for r in stored.to_pylist()] == [r[-1] for r in sent]
    assert run("copy", tmp_path) == 0
    assert stamps(tmp_path) == before


def test_only_the_month_of_a_session_loaded_again_is_written(db, tmp_path):
    run("copy", tmp_path)
    before = stamps(tmp_path)
    store(db, "chain_history", JULY[1], "^SPX", rows=9)
    assert run("verify", tmp_path) == 1
    assert run("copy", tmp_path) == 0
    assert [p for p, at in stamps(tmp_path).items() if at != before[p]] == [spx(tmp_path)]
    assert pq.read_metadata(spx(tmp_path)).num_rows == 15
    assert run("verify", tmp_path) == 0


def test_a_new_session_joins_its_month(db, tmp_path):
    run("copy", tmp_path)
    store(db, "chain_history", date(2025, 8, 4), "^SPX")
    assert run("copy", tmp_path) == 0
    assert pq.read_metadata(spx(tmp_path, "2025-08")).num_rows == 12


@pytest.mark.parametrize("fault", ["count", "duplicate"])
def test_what_is_wrong_in_postgres_does_not_replace_a_good_file(db, tmp_path, fault):
    run("copy", tmp_path)
    before = stamps(tmp_path)
    store(db, "chain_history", JULY[0], "^SPX")
    where = f"FROM {SCHEMA}.chain_history WHERE ticker = '^SPX' AND date = '{JULY[0]}' AND strike = 101"
    if fault == "count":
        db.execute(f"DELETE {where}")
    else:
        db.execute(f"INSERT INTO {SCHEMA}.chain_history SELECT * {where}")
        db.execute(f"UPDATE {SCHEMA}.chain_history_loads SET row_count = 7 WHERE ticker = '^SPX' AND date = '{JULY[0]}'")
    assert run("copy", tmp_path) == 1
    assert stamps(tmp_path) == before
    assert not list(tmp_path.rglob("*.partial"))


def test_a_session_gone_from_postgres_stays_in_the_copy_until_asked(db, tmp_path):
    run("copy", tmp_path)
    before = stamps(tmp_path)
    for table in ("chain_history", "chain_history_loads"):
        db.execute(f"DELETE FROM {SCHEMA}.{table} WHERE ticker = '^SPX' AND date IN ('{JULY[0]}', '{AUGUST[0]}')")
    assert run("copy", tmp_path) == 1
    assert stamps(tmp_path) == before
    assert run("copy", tmp_path, "--prune") == 0
    assert not spx(tmp_path, "2025-08").exists()
    assert pq.read_metadata(spx(tmp_path)).num_rows == 6
    assert run("verify", tmp_path) == 0


def test_prune_keeps_what_a_load_registered_meanwhile(db, tmp_path):
    run("copy", tmp_path)
    part = ("chain_history", "optionsdx", "^SPX", "2025-08")
    with copying.connect(dsn()) as conn:
        copying._prune(conn, tmp_path, part)
        assert spx(tmp_path, "2025-08").exists()
        db.execute(f"DELETE FROM {SCHEMA}.chain_history_loads WHERE ticker = '^SPX' AND date = '{AUGUST[0]}'")
        copying._prune(conn, tmp_path, part)
        assert not spx(tmp_path, "2025-08").exists()


def test_status_waits_for_a_write_about_to_commit(db, tmp_path, monkeypatch):
    """Its file has its name, its registry row is not there yet."""
    monkeypatch.setenv("OPTION_STORE", "both")
    run("copy", tmp_path)
    part = ("chain_history", "optionsdx", "^SPX", "2025-07")
    with copying.connect(dsn()) as conn:
        old = copying.registry(conn, part[0])[part]
        conn.rollback()
        db.execute(f"UPDATE {SCHEMA}.chain_history_loads SET loaded_at = clock_timestamp() WHERE ticker = '^SPX'")
        now = copying.registry(conn, part[0])[part]
        conn.rollback()
        assert not copying._settled(conn, tmp_path, part, now, None)
    assert run("copy", tmp_path) == 0
    with copying.connect(dsn()) as conn:
        assert copying._settled(conn, tmp_path, part, old, None)  # what status had read is out of date
    assert run("status", tmp_path) == 0


def test_other_users_may_read_whatever_the_umask(db, tmp_path):
    root = tmp_path / "files"
    before = os.umask(0o077)
    try:
        assert run("copy", root) == 0
        held = [root, *(p for t in copying.TABLES for p in (root / t, *(root / t).rglob("*")))]
        assert len(held) > 8 and all(p.stat().st_mode & 0o005 == (0o005 if p.is_dir() else 0o004) for p in held)
        for p in held:
            p.chmod(0o700 if p.is_dir() else 0o600)
        assert run("copy", root) == 0  # which has nothing to write
        assert all(p.stat().st_mode & 0o004 for p in held)
    finally:
        os.umask(before)


def test_emptied_tables_empty_nothing(db, tmp_path):
    run("copy", tmp_path)
    before = stamps(tmp_path)
    db.execute(f"TRUNCATE {SCHEMA}.chain_history, {SCHEMA}.chain_history_loads")
    assert run("copy", tmp_path, "--prune") == 1
    assert stamps(tmp_path) == before


def test_a_damaged_file_is_seen_and_written_again(db, tmp_path):
    run("copy", tmp_path)
    whole = spx(tmp_path).read_bytes()
    spx(tmp_path).write_bytes(whole[: len(whole) // 2])
    assert run("verify", tmp_path) == 1
    assert run("copy", tmp_path) == 0
    assert run("verify", tmp_path) == 0


def test_verify_sees_a_value_and_a_row_the_registry_does_not_know(db, tmp_path, caplog):
    run("copy", tmp_path)
    db.execute(f"UPDATE {SCHEMA}.chain_history SET bid = bid + 1e-15 WHERE ticker = 'SPY' AND strike = 103 AND date = '{JULY[0]}'")
    db.execute(f"INSERT INTO {SCHEMA}.chain_history_iv (source, date, ticker, expiry, root, option_type, strike) "
               "VALUES ('optionsdx', '2025-07-29', '^SPX', '2025-08-29', 'R', 'call', 1)")
    assert run("verify", tmp_path) == 1
    assert "SPY/2025-07 2025-07-30: not the values of Postgres" in caplog.text
    assert "chain_history_iv/optionsdx/^SPX: 19 rows in Postgres, 18 in the files" in caplog.text


def test_it_stops_when_short_of_disk_or_already_running(db, tmp_path):
    assert run("copy", tmp_path, "--min-free-gb", "1e9") == 3
    assert not stamps(tmp_path)
    with copying.only_one(tmp_path):
        assert run("copy", tmp_path) == 3


def test_the_connection_cannot_write(db):
    with copying.connect(dsn()) as conn, pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        conn.execute(f"DELETE FROM {SCHEMA}.chain_history")


def test_a_name_cannot_leave_the_folder(tmp_path):
    with pytest.raises(ValueError):
        copying.path_of(tmp_path, ("chain_history", "..", "SPY", "2025-07"))
    assert os.sep not in copying.path_of(tmp_path, ("chain_history", "s", "^SPX", "2025-07")).name


def test_the_reader_of_the_documentation(db, tmp_path):
    """docs/option-parquet.md's `months`, as a backtest would copy it."""
    pytest.importorskip("duckdb")
    text = (Path(__file__).parents[2] / "docs" / "option-parquet.md").read_text()
    space = {}
    exec(text.split("```python\n")[1].split("```")[0], space)
    run("copy", tmp_path)
    got = list(space["months"](tmp_path, "chain_history", "optionsdx", "^SPX", "2025-07", "2025-08",
                               ["date", "strike", "bid"], where="strike > 102"))
    assert [(month, len(rows["strike"])) for month, rows in got] == [("2025-07", 8), ("2025-08", 4)]
    assert got[0][1]["bid"][0] == 0.1 + 4 / 3.0  # the call first
    with pytest.raises(FileNotFoundError):
        list(space["months"](tmp_path, "chain_history", "optionsdx", "^SPX", "2025-08", "2025-09", ["strike"]))


def test_the_command_line(db, tmp_path, monkeypatch):
    monkeypatch.setattr(copying, "stop_on_signals", lambda: None)
    free = ["--min-free-gb", "0", "--min-memory-gb", "0"]
    assert main(["parquet-copy", "copy", str(tmp_path), *free]) == 0
    assert main(["parquet-copy", "verify", str(tmp_path), *free]) == 0
