"""options-chain-history-iv against a real Postgres: each (source, day) of the
history is computed apart, with the source in every key, and a routine run
recomputes only what is new, reloaded or of another method version (#51)."""

import dataclasses
import datetime
from pathlib import Path

import pandas as pd
import psycopg
import pytest
from psycopg import sql
from synthetic_options import DAY, SPOT, SPY_SPOT, quotes, spx_chain, ttm_to

from data_ingest.config import dsn
from data_ingest.core.database import Database, read_only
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
    """One source's chain (^SPX by default) of `day` in chain_history, with its load row,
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
            "INSERT INTO {}.{} SELECT %s, %s, t, 'test', %s, clock_timestamp() FROM unnest(%s::text[]) t "
            "ON CONFLICT (source, date, ticker) DO UPDATE SET loaded_at = EXCLUDED.loaded_at").format(
            sql.Identifier(SCHEMA), sql.Identifier(history.LOADS_TABLE)), (source, day, len(chain), sorted(chain["ticker"].unique())))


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
        assert source.days_to_compute(conn, window) == [
            ("thetadata", other, hiv.SCOPE["thetadata"]), ("optionsdx", DAY, hiv.SCOPE["optionsdx"])]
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
        assert source.days_to_compute(conn, Window(start=DAY, end=DAY)) == [("optionsdx", DAY, ("^SPX",))]
    run_source(db, source, Window(start=DAY, end=DAY))
    assert _loads(db)[("optionsdx", "^SPX", DAY)][3] == iv.METHOD_VERSION
    assert _count(db, "chain_history_iv", f"WHERE method_version <> {iv.METHOD_VERSION}") == 0


def _spx_and_spy():
    from synthetic_options import spy_chain

    index, spy = spx_chain(), spy_chain(expiries=(datetime.date(2027, 1, 15),))
    return pd.concat([index[index["root"] == "SPX"], spy.assign(root="SPY")], ignore_index=True)


def test_a_change_of_the_european_method_recomputes_the_index_alone(db, clean, monkeypatch):
    """An ETF day is minutes of trees: a version of the European chains only
    leaves the ETFs' rows as they are (#114)."""
    monkeypatch.setattr(iv, "_closes", lambda *_: {"^GSPC": SPOT})
    monkeypatch.setattr(hiv, "raw_closes", lambda *_: {"SPY": SPY_SPOT})
    _store_history(db, "optionsdx", chain=_spx_and_spy())
    source, window = _HistoryIV(), Window(start=DAY, end=DAY)
    run_source(db, source, window)
    before = _loads(db)
    spx, spy = ("optionsdx", "^SPX", DAY), ("optionsdx", "SPY", DAY)
    assert set(before) == {spx, spy}
    monkeypatch.setattr(iv, "METHOD_VERSION", iv.METHOD_VERSION + 1)
    run_source(db, source, window)
    after = _loads(db)
    assert after[spy] == before[spy] and after[spx][3] == iv.METHOD_VERSION
    assert _count(db, "chain_history_iv", "WHERE ticker = 'SPY'") == before[spy][1]
    with db.connect() as conn:
        assert source.days_to_compute(conn, window) == []
        # A version of the American method recomputes the whole day.
        monkeypatch.setattr(iv, "AMERICAN_METHOD_VERSION", iv.AMERICAN_METHOD_VERSION + 1)
        assert source.days_to_compute(conn, window) == [("optionsdx", DAY, hiv.SCOPE["optionsdx"])]


def test_the_day_count_of_the_curve_recomputes_the_index_and_the_etfs(db, clean, monkeypatch):
    """#111: the ETFs read the index's curve. A day of versions 7 (index) and 6
    (ETFs), those before the change, is due for both, and no row keeps an old
    version; the column the change adds is added to the table that lacks it."""
    monkeypatch.setattr(iv, "_closes", lambda *_: {"^GSPC": SPOT})
    monkeypatch.setattr(hiv, "raw_closes", lambda *_: {"SPY": SPY_SPOT})
    _store_history(db, "optionsdx", chain=_spx_and_spy())
    source, window = _HistoryIV(), Window(start=DAY, end=DAY)
    with monkeypatch.context() as before:
        before.setattr(iv, "METHOD_VERSION", 7)
        before.setattr(iv, "AMERICAN_METHOD_VERSION", 6)
        run_source(db, source, window)
    with db.connect() as conn:
        conn.execute(f'ALTER TABLE "{SCHEMA}".{hiv.EXPIRIES_TABLE} DROP COLUMN discount_ttm, DROP COLUMN carry_ttm')
        assert source.days_to_compute(conn, window) == [("optionsdx", DAY, hiv.SCOPE["optionsdx"])]
    run_source(db, source, window)
    assert {load[3] for load in _loads(db).values()} == {iv.METHOD_VERSION}
    for table in ("chain_history_iv", hiv.EXPIRIES_TABLE):
        assert _count(db, table, "WHERE method_version < 8") == 0 < _count(db, table)
    assert _count(db, hiv.EXPIRIES_TABLE, "WHERE discount_ttm IS NULL AND discount IS NOT NULL") == 0


def test_a_day_without_quotes_may_be_the_first_after_a_column_is_added(db, clean):
    """#111: a day that keeps no quote is written apart, before the tables get
    the columns of the new version."""
    _store_history(db, "thetadata")
    source, window = _HistoryIV(), Window(start=DAY, end=DAY)
    run_source(db, source, window)
    with db.connect() as conn:
        conn.execute(f'ALTER TABLE "{SCHEMA}".{hiv.EXPIRIES_TABLE} DROP COLUMN discount_ttm, DROP COLUMN carry_ttm')
    unknown = spx_chain()
    _store_history(db, "thetadata", chain=unknown[unknown["root"] == "SPX"].assign(root="SPXZ"))
    assert run_source(db, source, window) == 0
    assert _count(db, "chain_history_iv") == 0 == _count(db, hiv.LOADS_TABLE)
    assert _count(db, hiv.EXPIRIES_TABLE, "WHERE rejection_reason = 'unknown_root' AND discount_ttm IS NULL") > 0


def test_a_session_whose_index_moved_after_the_close_is_kept(db, clean, monkeypatch):
    """#113: the quotes, the expiries and the gap of a spot_mismatch session."""
    monkeypatch.setattr(iv, "_closes", lambda *_: {"^GSPC": SPOT * 1.02})
    chain = spx_chain()
    # The check reads the expiries within 30 days.
    ttm = ttm_to(datetime.date(2026, 12, 18), "am")
    near = quotes("^SPX", "SPX", datetime.date(2026, 12, 18), SPOT, 0.997, ttm, range(6500, 7900, 25))
    _store_history(db, "thetadata", chain=pd.concat([chain[chain["root"] == "SPX"], near], ignore_index=True))
    written = run_source(db, _HistoryIV(), Window(start=DAY, end=DAY))
    flag = int(iv.Flag.SPOT_MISMATCH)
    assert written == _count(db, "chain_history_iv", f"WHERE flags & {flag} <> 0") > 0
    assert _count(db, hiv.EXPIRIES_TABLE, "WHERE status = 'accepted'") > 0
    with db.connect() as conn:
        gap = conn.execute(f'SELECT spot_gap_bp FROM "{SCHEMA}".{hiv.LOADS_TABLE}').fetchone()[0]
    assert -250.0 < gap < -200.0


def test_the_gap_column_is_added_to_the_table_of_an_earlier_version(db, clean):
    _store_history(db, "thetadata")
    source = _HistoryIV()
    run_source(db, source, Window(start=DAY, end=DAY))
    with db.connect() as conn:
        conn.execute(f'ALTER TABLE "{SCHEMA}".{hiv.LOADS_TABLE} DROP COLUMN spot_gap_bp')
    run_source(db, source, Window.everything())
    assert _count(db, hiv.LOADS_TABLE) == 1


def test_a_dry_run_says_the_days_and_writes_nothing(db, clean):
    _store_history(db, "thetadata")
    said = _HistoryIV().plan(Database(read_only(db.dsn)), Window(start=DAY, end=DAY))
    assert "1 day(s) to compute" in said and f"thetadata {DAY}" in said
    with db.connect() as conn:
        assert conn.execute("SELECT to_regclass(%s)", (f"{SCHEMA}.chain_history_iv",)).fetchone()[0] is None


def test_a_source_out_of_scope_is_not_computed(db, clean):
    """The first run is SPX of OptionsDX and ThetaData (#51)."""
    _store_history(db, "github-mirror")
    with db.connect() as conn:
        assert _HistoryIV().days_to_compute(conn, Window.everything()) == []


def test_parallel_workers_write_what_one_process_writes(db, clean, monkeypatch):
    """CHAIN_HISTORY_IV_WORKERS changes the speed of a backfill, not a number:
    neither the quotes, the expiries, nor what the run says it wrote."""

    def expiries():
        with db.connect() as conn:
            return conn.execute(f'SELECT * FROM "{SCHEMA}".{hiv.EXPIRIES_TABLE} ORDER BY 1, 2, 3, 4, 5').fetchall()

    days = [DAY - datetime.timedelta(days=k) for k in range(3)]
    for day in days:
        _store_history(db, "optionsdx", day)
    written = run_source(db, _HistoryIV(), Window(start=days[-1], end=DAY))
    serial, stored = {key: value[1:3] for key, value in _loads(db).items()}, expiries()
    monkeypatch.setenv(hiv.WORKERS_VARIABLE, "2")
    assert run_source(db, _HistoryIV(), Window.everything()) == written > 0
    assert {key: value[1:3] for key, value in _loads(db).items()} == serial
    assert expiries() == stored
    assert run_source(db, _HistoryIV(), Window(start=days[-1], end=DAY)) == 0


def test_a_worker_changes_no_table(db, clean, monkeypatch):
    """Two workers adding the columns of the companion tables, already there or
    not, block each other: the run does it once, before them."""
    _store_history(db, "optionsdx", DAY)
    run_source(db, _HistoryIV(), Window(start=DAY, end=DAY))
    chain = spx_chain().query("root == 'SPX'").assign(bid=0.0, ask=0.0)  # a day that keeps no quote
    _store_history(db, "optionsdx", DAY, chain=chain)

    def refuse(*_):
        raise AssertionError("a worker altered a table")

    monkeypatch.setattr(hiv.OptionsChainHistoryIV, "ensure_companions", refuse)
    assert hiv._compute_and_write(db.dsn, _HistoryIV.table, ("optionsdx", DAY, hiv.SCOPE["optionsdx"])) == 0
    assert _loads(db) == {}


def test_a_failing_day_stops_a_parallel_run_which_then_resumes(db, clean, monkeypatch):
    """The error reaches the caller, the day that failed stores nothing, and
    the next run computes it."""
    before = DAY - datetime.timedelta(days=1)
    for day in (before, DAY):
        _store_history(db, "optionsdx", day)
    monkeypatch.setenv(hiv.WORKERS_VARIABLE, "2")
    run_source(db, _HistoryIV(), Window(start=before, end=before))
    with db.connect() as conn:
        conn.execute(f'ALTER TABLE "{SCHEMA}".{hiv.LOADS_TABLE} ADD CONSTRAINT refused CHECK (date <> %s) NOT VALID' % f"'{DAY}'")
    with pytest.raises(psycopg.errors.CheckViolation):
        run_source(db, _HistoryIV(), Window(start=before, end=DAY))
    with db.connect() as conn:
        assert conn.execute(f'SELECT DISTINCT date FROM "{SCHEMA}".chain_history_iv').fetchall() == [(before,)]
        conn.execute(f'ALTER TABLE "{SCHEMA}".{hiv.LOADS_TABLE} DROP CONSTRAINT refused')
    assert run_source(db, _HistoryIV(), Window(start=before, end=DAY)) > 0
    assert {key[2] for key in _loads(db)} == {before, DAY}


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


def test_the_chain_read_is_the_chain_stored(db, clean):
    """Every quote once, on its contract, a missing bid as NaN."""
    chain = spx_chain().sample(frac=1.0, random_state=1).reset_index(drop=True)
    chain.loc[::9, "bid"] = float("nan")
    _store_history(db, "optionsdx", chain=chain)
    key = ["ticker", "expiry", "root", "option_type", "strike"]
    with db.connect() as conn:
        read = hiv._history_chain(conn, SCHEMA, "optionsdx", ["^SPX"], DAY)
        assert hiv._history_chain(conn, SCHEMA, "optionsdx", ["SPY"], DAY).empty
    ours, theirs = (f[key + ["bid", "ask"]].sort_values(key, ignore_index=True)
                    for f in (read, chain[chain["ticker"] == "^SPX"]))
    pd.testing.assert_frame_equal(ours, theirs, check_dtype=False, check_exact=True)


def _indexes(db, schema=SCHEMA):
    with db.connect() as conn:
        rows = conn.execute("SELECT indexdef FROM pg_indexes WHERE schemaname = %s AND tablename = 'chain_history_iv'",
                            (schema,)).fetchall()
    return [definition for (definition,) in rows]


NEW_KEY = "(source, ticker, date, expiry, root, option_type, strike)"


def test_one_index_answers_a_ticker_s_days_and_refuses_a_duplicate(db, clean):
    _store_history(db, "optionsdx")
    run_source(db, _HistoryIV(), Window(start=DAY, end=DAY))
    (index,) = _indexes(db)
    assert index.startswith("CREATE UNIQUE INDEX") and index.endswith(NEW_KEY)
    with db.connect() as conn, pytest.raises(psycopg.errors.UniqueViolation):
        conn.execute(f'INSERT INTO "{SCHEMA}".chain_history_iv SELECT * FROM "{SCHEMA}".chain_history_iv LIMIT 1')


def test_the_checksum_follows_every_stored_value(db, clean):
    """It does not depend on the order of the rows, and any value changes it."""
    _store_history(db, "optionsdx")
    source, window = _HistoryIV(), Window(start=DAY, end=DAY)
    run_source(db, source, window)
    first = _loads(db)[("optionsdx", "^SPX", DAY)][2]
    assert first.startswith("h1:")
    columns = ", ".join(f'c."{name}"' for name in iv._CHECKSUM_COLUMNS)
    query = f"SELECT 'h1:' || sum(hash_record_extended(ROW({columns}), 0)) FROM \"{SCHEMA}\".chain_history_iv c"
    with db.connect() as conn:
        assert conn.execute(query).fetchone()[0] == first
        for name in ("implied_vol", "bid", "flags"):
            with conn.transaction(force_rollback=True):
                changed = conn.execute(
                    f'UPDATE "{SCHEMA}".chain_history_iv SET {name} = {name} + 1 WHERE ctid = '
                    f'(SELECT min(ctid) FROM "{SCHEMA}".chain_history_iv WHERE {name} IS NOT NULL)').rowcount
                assert changed == 1 and conn.execute(query).fetchone()[0] != first


def test_a_day_stored_short_is_refused(db, clean, monkeypatch):
    """The registry never vouches for rows that were computed and not stored."""
    _store_history(db, "optionsdx")
    write = hiv.binary_copy.write
    monkeypatch.setattr(hiv.binary_copy, "write",
                        lambda cur, table, columns, frame: write(cur, table, columns, frame.iloc[1:]))
    with pytest.raises(Exception, match="rows stored"):
        run_source(db, _HistoryIV(), Window(start=DAY, end=DAY))
    assert _count(db, "chain_history_iv") == 0 and _loads(db) == {}


def test_the_table_of_before_gets_the_new_key(db, clean):
    """scripts/reorder_chain_history_iv_key.sql, on a table with the date first:
    the same rows, one index, and the routine run leaves it alone."""
    script = (Path(__file__).parents[2] / "scripts" / "reorder_chain_history_iv_key.sql").read_text()
    old = dataclasses.replace(
        _HistoryIV.table, primary_key=("source", "date", "ticker", "expiry", "root", "option_type", "strike"),
        indexes=(("source", "ticker", "date"),))
    db.ensure_table(old, hiv.OptionsChainHistoryIV.write_mode)
    assert len(_indexes(db)) == 2
    _store_history(db, "optionsdx")
    source, window = _HistoryIV(), Window(start=DAY, end=DAY)
    run_source(db, source, window)
    rows = _count(db, "chain_history_iv")
    statements = "\n".join(line for line in script.splitlines() if not line.startswith(("--", "\\")))
    with psycopg.connect(dsn(), autocommit=True) as conn:
        for statement in statements.replace("options.", f"{SCHEMA}.").split(";"):
            if statement.strip():
                conn.execute(statement)
    run_source(db, source, window)
    (index,) = _indexes(db)
    assert "UNIQUE" in index and index.endswith(NEW_KEY) and _count(db, "chain_history_iv") == rows > 0
