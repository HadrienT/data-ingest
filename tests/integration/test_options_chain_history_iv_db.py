"""options-chain-history-iv against a real Postgres: each (source, day) of the
history is computed apart, with the source in every key, and a routine run
recomputes only what is new, reloaded or of another method version (#51)."""

import dataclasses
import datetime

import psycopg
import pytest
from psycopg import sql
from synthetic_options import DAY, spx_chain

from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.sources import _chain_history as history
from data_ingest.sources import options_chain_history_iv as hiv
from data_ingest.sources import options_chain_iv as iv

pytestmark = pytest.mark.postgres

SCHEMA = "test_options_history_iv"


class _HistoryIV(hiv.OptionsChainHistoryIV):
    table = dataclasses.replace(hiv.OptionsChainHistoryIV.table, schema=SCHEMA)


@pytest.fixture(scope="module")
def db():
    try:
        with psycopg.connect(dsn(), connect_timeout=3):
            pass
    except Exception as exc:
        pytest.skip(f"No Postgres reachable at {dsn()}: {exc}")
    return Database(dsn())


@pytest.fixture
def clean(db):
    with db.connect() as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE')
    yield
    with db.connect() as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE')


def _store_history(db, source: str, day=DAY, chain=None):
    """One source's ^SPX chain of `day` in chain_history, with its load row,
    as a loader writes them."""
    spec = dataclasses.replace(history.TABLE, schema=SCHEMA)
    if chain is None:
        chain = spx_chain()
        chain = chain[chain["root"].isin(["SPX", "SPXW"])]
    chain = chain.assign(date=day, source=source)
    for column in ("bid_size", "ask_size", "last_price", "volume", "open_interest", "underlying_price", "quote_time"):
        chain[column] = None
    chain["last_trade_date"] = None
    db.ensure_table(spec, history.ChainHistoryLoader.write_mode)
    db.write(spec, chain, history.ChainHistoryLoader.write_mode)
    with db.connect() as conn:
        conn.execute(sql.SQL(
            "CREATE TABLE IF NOT EXISTS {}.{} (source TEXT NOT NULL, date DATE NOT NULL, ticker TEXT NOT NULL, "
            "origin TEXT NOT NULL, row_count INTEGER NOT NULL, loaded_at TIMESTAMPTZ NOT NULL, "
            "PRIMARY KEY (source, date, ticker))").format(sql.Identifier(SCHEMA), sql.Identifier(history.LOADS_TABLE)))
        conn.execute(sql.SQL(
            "INSERT INTO {}.{} VALUES (%s, %s, '^SPX', 'test', %s, clock_timestamp()) "
            "ON CONFLICT (source, date, ticker) DO UPDATE SET loaded_at = EXCLUDED.loaded_at").format(
            sql.Identifier(SCHEMA), sql.Identifier(history.LOADS_TABLE)), (source, day, len(chain)))


def _loads(db):
    with db.connect() as conn:
        rows = conn.execute(
            f'SELECT source, ticker, date, loaded_at, row_count, checksum, method_version, curve_source '
            f'FROM "{SCHEMA}".{hiv.LOADS_TABLE}'
        ).fetchall()
    return {(r[0], r[1], r[2]): r[3:] for r in rows}


def _count(db, table, where=""):
    with db.connect() as conn:
        return conn.execute(f'SELECT count(*) FROM "{SCHEMA}".{table} {where}').fetchone()[0]


def test_each_source_of_a_day_is_computed_apart(db, clean):
    _store_history(db, "optionsdx")
    _store_history(db, "thetadata")
    written = run_source(db, _HistoryIV(), Window(start=DAY, end=DAY))

    assert written == _count(db, "chain_history_iv") > 0
    per_source = _count(db, "chain_history_iv", "WHERE source = 'optionsdx'")
    assert per_source == _count(db, "chain_history_iv", "WHERE source = 'thetadata'") == written // 2
    loads = _loads(db)
    assert set(loads) == {("optionsdx", "^SPX", DAY), ("thetadata", "^SPX", DAY)}
    for _, row_count, checksum, version, curve in loads.values():
        assert row_count == per_source and checksum and version == iv.METHOD_VERSION and curve == "parity"
    # The same quotes give the same numbers whatever the source.
    assert len({checksum for _, _, checksum, _, _ in loads.values()}) == 1
    expiries = _count(db, hiv.EXPIRIES_TABLE, "WHERE source = 'optionsdx' AND status = 'accepted'")
    assert expiries == len(set(map(tuple, spx_chain().query("root == 'SPX'")[["expiry", "root"]].values)))


def test_a_routine_run_recomputes_only_what_is_new_or_reloaded(db, clean):
    other = DAY - datetime.timedelta(days=1)
    _store_history(db, "optionsdx", DAY)
    _store_history(db, "optionsdx", other)
    source = _HistoryIV()
    window = Window(start=other, end=DAY)
    run_source(db, source, window)
    before = _loads(db)

    with db.connect() as conn:
        assert source.days_to_compute(conn, window) == []
    _store_history(db, "optionsdx", DAY)  # a reload of the chain
    _store_history(db, "thetadata", other)  # a new source for the other day
    with db.connect() as conn:
        assert source.days_to_compute(conn, window) == [("thetadata", other), ("optionsdx", DAY)]
        assert len(source.days_to_compute(conn, Window.everything())) == 3

    run_source(db, source, window)
    after = _loads(db)
    assert after[("optionsdx", "^SPX", other)] == before[("optionsdx", "^SPX", other)]
    assert after[("optionsdx", "^SPX", DAY)][0] > before[("optionsdx", "^SPX", DAY)][0]
    assert ("thetadata", "^SPX", other) in after


def test_another_method_version_is_recomputed(db, clean, monkeypatch):
    _store_history(db, "optionsdx")
    source = _HistoryIV()
    run_source(db, source, Window(start=DAY, end=DAY))
    monkeypatch.setattr(iv, "METHOD_VERSION", iv.METHOD_VERSION + 1)
    with db.connect() as conn:
        assert source.days_to_compute(conn, Window(start=DAY, end=DAY)) == [("optionsdx", DAY)]
    run_source(db, source, Window(start=DAY, end=DAY))
    assert _loads(db)[("optionsdx", "^SPX", DAY)][3] == iv.METHOD_VERSION
    assert _count(db, "chain_history_iv", f"WHERE method_version <> {iv.METHOD_VERSION}") == 0


def test_a_source_out_of_scope_is_not_computed(db, clean):
    """The first run is SPX of OptionsDX and ThetaData (#51)."""
    _store_history(db, "github-mirror")
    with db.connect() as conn:
        assert _HistoryIV().days_to_compute(conn, Window.everything()) == []


def test_parallel_workers_write_what_one_process_writes(db, clean, monkeypatch):
    """CHAIN_HISTORY_IV_WORKERS changes the speed of a backfill, not a number."""
    days = [DAY - datetime.timedelta(days=k) for k in range(3)]
    for day in days:
        _store_history(db, "optionsdx", day)
    run_source(db, _HistoryIV(), Window(start=days[-1], end=DAY))
    serial = {key: value[1:3] for key, value in _loads(db).items()}
    monkeypatch.setenv(hiv.WORKERS_VARIABLE, "2")
    run_source(db, _HistoryIV(), Window.everything())
    assert {key: value[1:3] for key, value in _loads(db).items()} == serial


def test_an_etf_of_the_mirror_takes_the_curve_of_another_source(db, clean):
    """The GitHub mirror has no index options: its curve is the same
    session's ^SPX chain of ThetaData, else OptionsDX (#51)."""
    from synthetic_options import spy_chain

    _store_history(db, "optionsdx")
    mirror = spy_chain()
    _store_history(db, "github-mirror", chain=mirror.assign(root=mirror["ticker"]))
    with db.connect() as conn:
        _, _, curve_input = hiv.load_inputs(conn, "github-mirror", DAY, SCHEMA)
    assert curve_input == "optionsdx"
