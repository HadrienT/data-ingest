"""`OPTION_STORE`: the option history written to Postgres, to files, or to both
is the same history, read back the same, at every step of the switch."""

import dataclasses
import datetime
import importlib.util
import multiprocessing
import shutil
from datetime import date
from pathlib import Path

import pandas as pd
import psycopg
import pyarrow.parquet as pq
import pytest
from synthetic_options import DAY, SPOT, SPY_SPOT, spx_chain, spy_chain

from data_ingest.cli import stored
from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.options import option_files, option_store, parquet_copy
from data_ingest.sources import _chain_history as history
from data_ingest.sources import options_chain_history_iv as hiv
from data_ingest.sources import options_chain_iv as iv
from data_ingest.sources.dataset_coverage import last_day

pytestmark = pytest.mark.postgres

SCHEMA = "test_option_store"
#: Two sessions of November, one of October: two files a ticker.
DAYS = [date(2026, 10, 30), date(2026, 11, 24), DAY]
WINDOW = Window(start=DAYS[0], end=DAYS[-1])
WAYS = ["postgres", "both", "files-first", "files"]


class Loader(history.ChainHistoryLoader):
    table = dataclasses.replace(history.TABLE, schema=SCHEMA)
    name = "made-up"

    def __init__(self, source, days, chain):
        super().__init__()
        if chain is not None and "volume" in chain:
            chain = chain.astype({"bid_size": "Int64", "volume": "Int64"})
        self.history_source, self.days, self.chain = source, days, chain

    def units(self):
        for day in self.days:
            yield history.Unit(f"{day}:{pd.util.hash_pandas_object(self.chain).sum()}", day, day,
                               lambda day=day: self.chain.assign(date=day))


class HistoryIV(hiv.OptionsChainHistoryIV):
    table = dataclasses.replace(hiv.OptionsChainHistoryIV.table, schema=SCHEMA)


@pytest.fixture
def db(monkeypatch, tmp_path):
    try:
        with psycopg.connect(dsn(), connect_timeout=3):
            pass
    except psycopg.OperationalError as exc:
        pytest.skip(f"No Postgres reachable: {exc}")
    monkeypatch.setattr(parquet_copy, "SCHEMA", SCHEMA)
    monkeypatch.setattr(option_files, "WAIT_SECONDS", 0.05)
    monkeypatch.setenv("PARQUET_MIN_FREE_GB", "0.01")
    monkeypatch.setattr(iv, "_closes", lambda *_: {"^GSPC": SPOT})
    monkeypatch.setattr(hiv, "raw_closes", lambda *_: {"SPY": SPY_SPOT})
    database = Database(dsn())

    def use(store, folder="files"):
        monkeypatch.setenv("OPTION_STORE", store)
        monkeypatch.setenv("PARQUET_DIR", str(tmp_path / folder))

    def clear():
        with database.connect() as conn:
            conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")

    database.use, database.clear = use, clear
    clear()
    yield database
    clear()


def index_chain():
    chain = spx_chain()
    chain = chain[chain["root"] == "SPX"].reset_index(drop=True)
    chain["bid_size"], chain["volume"] = range(len(chain)), 2 ** 40
    chain.loc[::11, ["bid", "volume"]] = None
    chain["quote_time"] = pd.Timestamp("2026-11-24T22:15:03.613457Z")
    return chain


def etf_chain():
    chain = spy_chain(expiries=(date(2027, 1, 15),))
    return chain.assign(root="SPY")


def load(db, days=DAYS):
    run_source(db, Loader("optionsdx", days, pd.concat([index_chain(), etf_chain()], ignore_index=True)), Window.everything())
    run_source(db, Loader("github-mirror", days, etf_chain()), Window.everything())


def answers(db):
    """All that a reader can ask: the rows of both tables, the companions, the
    registries without their clocks, what the status and the coverage say."""
    out = {}
    with db.connect() as conn:
        for table, spec in (("chain_history", Loader.table), ("chain_history_iv", HistoryIV.table)):
            for source, ticker in (("optionsdx", "^SPX"), ("optionsdx", "SPY"), ("github-mirror", "SPY")):
                rows = option_store.rows(conn, table, source, ticker, DAYS[0], DAYS[-1], spec.column_names, schema=SCHEMA)
                assert len(rows)
                out[table, source, ticker] = rows
        for table, columns in ((history.LOADS_TABLE, "source, date, ticker, origin, row_count"),
                               (hiv.LOADS_TABLE, "source, ticker, date, row_count, method_version, curve_source, "
                                                 "curve_input_source, spot_gap_bp, dividend_count"),
                               (hiv.EXPIRIES_TABLE, "*"), (hiv.DIVIDENDS_TABLE, "*")):
            out[table] = conn.execute(f"SELECT {columns} FROM {SCHEMA}.{table} ORDER BY 1, 2, 3, 4, 5").fetchall()
        index = iv._index_history(conn, SCHEMA, DAY)
        assert index.empty  # ThetaData's alone
        out["read"] = [f.sort_values(["expiry", "root", "option_type", "strike"], ignore_index=True)
                       for f in (hiv._history_chain(conn, SCHEMA, "optionsdx", ["^SPX", "SPY"], DAYS[1]),)][0]
        for source in (Loader("optionsdx", [], None), HistoryIV()):
            out[source.name] = [last_day(conn, source, d) for d in source.datasets()], stored(db, source)
    return out


def assert_same(got, expected):
    assert set(got) == set(expected)
    for name, value in expected.items():
        if isinstance(value, pd.DataFrame):
            pd.testing.assert_frame_equal(got[name], value, check_exact=True, obj=str(name))
        else:
            assert got[name] == value, name


def test_every_way_gives_the_same_history(db):
    said = {}
    for way in WAYS:
        db.clear()
        db.use(way, way)
        load(db)
        written = run_source(db, HistoryIV(), WINDOW)
        said[way] = {**answers(db), "written": written}
        assert run_source(db, HistoryIV(), WINDOW) == 0  # nothing is due again
        with db.connect() as conn:
            tables = [conn.execute("SELECT to_regclass(%s)", (f"{SCHEMA}.{t}",)).fetchone()[0] for t in option_files.TABLES]
            assert (tables == [None, None]) == (way == "files")
        if way != "postgres":
            with parquet_copy.connect(dsn()) as conn:
                check = parquet_copy.status if way == "files" else parquet_copy.verify
                report = check(conn, option_store.root())
                assert report.problems == [] and report.current == 2 * 3 * 2
    for way in WAYS[1:]:
        assert_same(said[way], said["postgres"])


def test_the_switch_step_by_step_then_the_tables_dropped(db):
    """The files filled by the copy, sessions added at each step, one read after another."""
    db.use("postgres")
    load(db, DAYS[:1])
    run_source(db, HistoryIV(), WINDOW)
    with parquet_copy.connect(dsn()) as conn:
        assert parquet_copy.copy(conn, option_store.root()).problems == []
    db.use("both")
    load(db, DAYS[:2])
    run_source(db, HistoryIV(), WINDOW)
    db.use("files-first")
    load(db, DAYS)
    run_source(db, HistoryIV(), WINDOW)
    seen = answers(db)
    db.use("both")  # and back
    assert_same(answers(db), seen)
    db.use("files")
    with db.connect() as conn:
        for table in option_files.TABLES:
            conn.execute(f"DROP TABLE {SCHEMA}.{table}")
    assert_same(answers(db), seen)
    # A recompute of everything, by two processes, on files alone.
    before = {p: pq.read_table(p, partitioning=None) for p in option_store.root().glob("chain_history_iv/*/*/*.parquet")}
    run_source(db, HistoryIV(), Window.everything())
    assert_same(answers(db), seen)
    assert all(option_store.same(pq.read_table(p, partitioning=None), rows) for p, rows in before.items())
    with parquet_copy.connect(dsn()) as conn:
        assert parquet_copy.status(conn, option_store.root()).problems == []


def test_a_month_recomputed_by_two_processes(db, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setenv("PARQUET_MIN_FREE_GB", "0.01")
    db.use("files")
    days = [DAY - datetime.timedelta(days=k) for k in (0, 1, 2, 30)]
    run_source(db, Loader("optionsdx", days, index_chain()), Window.everything())
    run_source(db, Loader("thetadata", days, index_chain()), Window.everything())
    window = Window(start=days[-1], end=DAY)
    monkeypatch.setenv(hiv.WORKERS_VARIABLE, "2")
    written = run_source(db, HistoryIV(), window)
    with db.connect() as conn:
        rows = [len(option_store.rows(conn, "chain_history_iv", s, "^SPX", days[-1], DAY, ["strike"], schema=SCHEMA))
                for s in ("optionsdx", "thetadata")]
    assert written == sum(rows) > 0 and rows[0] == rows[1]
    assert run_source(db, HistoryIV(), window) == 0


@pytest.mark.parametrize("way", ["both", "files"])
def test_a_reload_replaces_its_session_and_leaves_the_month(db, way):
    db.use(way)
    load(db)
    other = spx_chain()
    other = other[(other["root"] == "SPX") & (other["strike"] > 7000)]
    before = _rows(db, DAYS[1])
    run_source(db, Loader("optionsdx", [DAY], other), Window.everything())
    assert len(_rows(db, DAY)) == len(other)
    pd.testing.assert_frame_equal(_rows(db, DAYS[1]), before)


def _rows(db, day, table="chain_history"):
    with db.connect() as conn:
        found = option_store.files(conn, table, "optionsdx", "^SPX", day, day, schema=SCHEMA)
        return None if found is None else found.to_pandas()


@pytest.mark.parametrize("way", ["both", "files"])
def test_a_ticker_that_keeps_no_quote_leaves_the_files(db, way):
    db.use(way)
    load(db)
    run_source(db, HistoryIV(), WINDOW)
    assert _rows(db, DAY, "chain_history_iv") is not None
    nothing = index_chain().assign(bid=0.0, ask=0.0)
    run_source(db, Loader("optionsdx", [DAY], nothing), Window.everything())
    run_source(db, HistoryIV(), WINDOW)
    assert _rows(db, DAY, "chain_history_iv") is None and len(_rows(db, DAYS[1], "chain_history_iv"))


@pytest.mark.parametrize("way", ["both", "files"])
@pytest.mark.parametrize("fault", ["prepare", "disk"])
def test_a_failed_write_leaves_both_sides_as_they_were(db, monkeypatch, way, fault):
    db.use(way)
    load(db, DAYS[:2])
    before = {p: p.read_bytes() for p in option_store.root().rglob("*.parquet")}
    with monkeypatch.context() as broken:
        if fault == "disk":
            broken.setenv("PARQUET_MIN_FREE_GB", "1e9")
        else:
            whole, calls = option_store.prepare, []

            def prepare(*args):
                calls.append(args)
                if len(calls) == 2:
                    raise OSError("no space left")
                return whole(*args)

            broken.setattr(option_store, "prepare", prepare)
        with pytest.raises((OSError, option_store.NoRoom)):
            load(db)
    assert {p: p.read_bytes() for p in option_store.root().rglob("*.parquet")} == before
    assert not list(option_store.root().rglob("*.partial"))
    with db.connect() as conn:
        assert conn.execute(f"SELECT max(date) FROM {SCHEMA}.chain_history_loads").fetchone()[0] == DAYS[1]
    load(db)  # what failed is due again
    assert len(_rows(db, DAY))


def test_files_ahead_of_the_registry_are_refused_then_loaded_again(db, monkeypatch):
    """A crash between the names of the files and the commit."""
    db.use("files")
    load(db, DAYS[:2])
    with monkeypatch.context() as broken:
        whole = option_store.replace_sessions

        def crash(*args):
            whole(*args)
            raise KeyboardInterrupt

        broken.setattr(option_store, "replace_sessions", crash)
        with pytest.raises(KeyboardInterrupt):
            load(db)
    with db.connect() as conn, pytest.raises(option_files.OptionFilesError, match=str(DAY)):
        option_store.files(conn, "chain_history", "optionsdx", "^SPX", DAYS[1], DAY, schema=SCHEMA)
    load(db)
    assert len(_rows(db, DAY)) == len(_rows(db, DAYS[1]))


def test_a_reader_refuses_what_is_missing_stale_or_damaged(db):
    db.use("files")
    load(db)
    path = option_store.path_of(option_store.root(), ("chain_history", "optionsdx", "^SPX", "2026-11"))
    whole = path.read_bytes()
    with db.connect() as conn:
        path.write_bytes(whole[: len(whole) // 2])
        with pytest.raises(option_files.OptionFilesError, match="not readable"):
            _rows(db, DAY)
        path.unlink()
        with pytest.raises(option_files.OptionFilesError, match="missing"):
            _rows(db, DAY)
        path.write_bytes(whole)
        conn.execute(f"UPDATE {SCHEMA}.chain_history_loads SET loaded_at = now() WHERE date = '{DAY}'")
        conn.commit()
        with pytest.raises(option_files.OptionFilesError, match="registry"):
            _rows(db, DAY)
        assert len(_rows(db, DAYS[1]))
    with pytest.raises(option_store.Mismatch):  # nor does a write build on a damaged file
        path.write_bytes(b"x")
        run_source(db, Loader("optionsdx", [DAY], index_chain().iloc[5:]), Window.everything())


def _add(folder, ticker, day):
    frame = index_chain().assign(date=day, source="thetadata", ticker=ticker)
    for name in Loader.table.column_names:
        if name not in frame:
            frame[name] = None
    rows = option_store.to_arrow(Loader.table, frame)
    with option_store.locked(folder, option_store.parts_of("chain_history", "thetadata", [(ticker, day)])):
        option_store.replace_sessions("chain_history", "thetadata", {(ticker, day): (rows, 1)}, folder)


def test_two_writers_of_one_month_lose_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("PARQUET_MIN_FREE_GB", "0.01")
    days = [date(2026, 11, d) for d in (2, 3, 4, 5, 6, 9)]
    with multiprocessing.get_context("spawn").Pool(3) as pool:
        pool.starmap(_add, [(tmp_path, "^SPX", day) for day in days])
    path = option_store.path_of(tmp_path, ("chain_history", "thetadata", "^SPX", "2026-11"))
    assert list(option_store.footer(path)["sessions"]) == [d.isoformat() for d in days]
    assert pq.read_metadata(path).num_rows == len(days) * len(index_chain())


def _command(action, *more, root=None):
    parser = parquet_copy.argparse.ArgumentParser()
    parquet_copy.add_arguments(parser)
    return parquet_copy.run(parser.parse_args(
        [action, str(root or option_store.root()), "--min-free-gb", "0", "--min-memory-gb", "0", *more]), dsn())


def _flip(path, column):
    """Turns one bit in the middle of a column's data."""
    chunk = next(c for c in map(pq.read_metadata(path).row_group(0).column, range(100)) if c.path_in_schema == column)
    content = bytearray(path.read_bytes())
    content[chunk.data_page_offset + chunk.total_compressed_size // 2] ^= 4
    path.write_bytes(content)


def test_once_the_files_are_alone_they_are_checked_without_the_tables(db, tmp_path):
    db.use("files")
    load(db)
    run_source(db, HistoryIV(), WINDOW)
    before = {p: p.stat().st_mtime_ns for p in option_store.root().rglob("*.parquet")}
    assert _command("copy") == 1  # the tables are the older side
    assert _command("status") == _command("check") == 0
    assert {p: p.stat().st_mtime_ns for p in before} == before
    backup = tmp_path / "backup"
    shutil.copytree(option_store.root(), backup, ignore=shutil.ignore_patterns(".locks"))
    assert _command("check", root=backup) == 0
    assert not (backup / ".locks").exists()  # it may be mounted read-only
    path = option_store.path_of(backup, ("chain_history_iv", "optionsdx", "^SPX", "2026-11"))
    whole = path.read_bytes()
    _flip(path, "implied_vol")
    assert _command("status", root=backup) == 0  # the footer is whole
    assert _command("check", root=backup) == 1
    path.write_bytes(whole)
    assert _command("check", root=backup) == 0
    path.unlink()
    assert _command("check", root=backup) == 1


def test_a_flipped_bit_is_an_error_for_every_reader(db):
    db.use("both")
    load(db)
    _flip(option_store.path_of(option_store.root(), ("chain_history", "optionsdx", "^SPX", "2026-11")), "bid")
    db.use("files-first")
    with pytest.raises(option_files.OptionFilesError, match="not readable"):
        _rows(db, DAY)
    assert _command("verify", "--table", "chain_history") == 1
    with pytest.raises(OSError):  # nor is it written again under a good checksum
        run_source(db, Loader("optionsdx", [DAY], index_chain().iloc[5:]), Window.everything())


@pytest.mark.parametrize("dropped", [False, True])
def test_going_back_from_the_files_alone(db, dropped):
    db.use("files-first")
    load(db, DAYS[:2])
    run_source(db, HistoryIV(), WINDOW)
    db.use("files")
    load(db)  # a day the tables miss
    run_source(db, Loader("optionsdx", [DAYS[1]], index_chain().iloc[5:]), Window.everything())  # and one they have wrong
    run_source(db, HistoryIV(), WINDOW)
    expected = answers(db)
    if dropped:
        with db.connect() as conn:
            conn.execute(f"DROP TABLE {SCHEMA}.chain_history, {SCHEMA}.chain_history_iv")
    assert _command("restore") == 1  # `files` still leaves them behind
    db.use("files-first")
    if not dropped:
        assert _command("verify") == 1
    assert _command("restore") == 0
    assert _command("verify") == 0
    db.use("postgres", "nowhere")
    assert_same(answers(db), expected)


def test_a_table_left_behind_does_not_read_as_a_day_without_quotes(db):
    db.use("files-first")
    load(db, DAYS[:2])
    db.use("files")
    load(db)
    db.use("both")
    with db.connect() as conn, pytest.raises(option_store.Mismatch, match="restore"):
        hiv._history_chain(conn, SCHEMA, "optionsdx", ["^SPX", "SPY"], DAY)
    with pytest.raises(option_store.Mismatch, match="restore"):
        run_source(db, HistoryIV(), WINDOW)


@pytest.mark.parametrize("way", ["postgres", "both", "files-first"])
def test_a_lost_setting_does_not_create_the_dropped_tables_again(db, way):
    db.use("files")
    load(db, DAYS[:2])
    db.use(way)
    with pytest.raises(option_store.Mismatch, match="OPTION_STORE=files"):
        load(db)
    with pytest.raises(option_store.Mismatch, match="OPTION_STORE=files"):
        run_source(db, HistoryIV(), WINDOW)
    with db.connect() as conn:
        if way != "files-first":  # which reads the files
            with pytest.raises(option_store.Mismatch, match="OPTION_STORE=files"):
                iv._index_history(conn, SCHEMA, DAY)
        assert conn.execute("SELECT to_regclass(%s)", (f"{SCHEMA}.chain_history",)).fetchone()[0] is None


def test_a_recompute_that_crashed_before_its_commit_is_due_again(db, monkeypatch):
    db.use("files")
    load(db)
    run_source(db, HistoryIV(), WINDOW)
    expected = answers(db)
    with db.connect() as conn:
        assert HistoryIV().days_to_compute(conn, WINDOW) == []
    with monkeypatch.context() as broken:
        whole = option_store.replace_sessions

        def crash(*args):
            whole(*args)
            raise KeyboardInterrupt

        broken.setattr(option_store, "replace_sessions", crash)
        with pytest.raises(KeyboardInterrupt):
            run_source(db, HistoryIV(), Window(start=WINDOW.start, end=WINDOW.end, full=True))
    with db.connect() as conn:
        assert HistoryIV().days_to_compute(conn, WINDOW)
    run_source(db, HistoryIV(), WINDOW)
    assert_same(answers(db), expected)
    assert _command("check") == 0


def test_an_unknown_setting_is_an_error(monkeypatch):
    monkeypatch.setenv("OPTION_STORE", "parquet")
    with pytest.raises(ValueError, match="files-first"):
        option_store.store()


def _script(name):
    path = Path(__file__).resolve().parents[2] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_scripts_read_a_session_from_either_side(db, monkeypatch):
    """The scripts name the schema `options`: here a database of its own would
    be needed, so `rows` is sent to the test's."""
    whole = option_store.rows
    monkeypatch.setattr(option_store, "rows", lambda *args: whole(*args, schema=SCHEMA))
    db.use("both")
    load(db)
    grid, roots, short = _script("check_chain_history"), _script("measure_optionsdx_spx_roots"), _script("measure_short_end")
    grid._WORK[:] = [("optionsdx", DAY, "^SPX")]
    said = {}

    def read(query):
        with db.connect() as conn:
            return iv._read(conn, query.replace("options.", f"{SCHEMA}."), None)

    for way in ("both", "files-first"):
        db.use(way)
        key = ["expiry", "root", "option_type", "strike"]
        last = date(2027, 6, 17)
        with db.connect() as conn:
            said[way] = (grid._from_db(0), roots.chain(conn, "optionsdx", DAY, last).sort_values(key, ignore_index=True),
                         short.chain_of(read, "optionsdx", DAY, date(2027, 1, 15), last).sort_values(key, ignore_index=True))
    assert str(said["both"][0]) == str(said["files-first"][0]) and said["both"][0][0]["rows"] == len(index_chain())
    for old, new in zip(said["both"][1:], said["files-first"][1:]):
        assert len(old)
        pd.testing.assert_frame_equal(new, old, check_dtype=False, check_exact=True)
