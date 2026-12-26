"""options-chain-iv against a real Postgres: a run computes the stored
snapshot days, writes the quotes, expiries and registry in one transaction,
and a routine run recomputes only the days that changed."""

import dataclasses
import datetime

import pandas as pd
import psycopg
import pytest
from synthetic_options import DAY, SPOT, SPY_DIVIDENDS, SPY_SPOT, spx_chain, spy_chain

from data_ingest.config import dsn
from data_ingest.core.database import Database, read_only
from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.sources import options_chain_iv as iv
from data_ingest.sources.options_chain import OptionsChainSnapshot

pytestmark = pytest.mark.postgres

SCHEMA = "test_options_iv"


class _Chain(OptionsChainSnapshot):
    table = dataclasses.replace(OptionsChainSnapshot.table, schema=SCHEMA)


class _IV(iv.OptionsChainIV):
    table = dataclasses.replace(iv.OptionsChainIV.table, schema=SCHEMA)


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


def _store_snapshot(db, day=DAY, chain=None):
    chain = (spx_chain() if chain is None else chain).assign(date=day)
    chain["contract_symbol"] = None
    chain["last_trade_date"] = None
    for column in ("last_price", "implied_volatility"):
        chain[column] = None
    chain["volume"] = 0
    chain["open_interest"] = 0
    source = _Chain()
    db.ensure_table(source.table, source.write_mode, companions=source.ensure_companions)
    db.write(source.table, chain, source.write_mode, after_write=source.after_write)


def _count(db, table, where=""):
    with db.connect() as conn:
        return conn.execute(f'SELECT count(*) FROM "{SCHEMA}".{table} {where}').fetchone()[0]


def _loads(db):
    with db.connect() as conn:
        rows = conn.execute(
            f'SELECT ticker, date, loaded_at, row_count, checksum, method_version, curve_source '
            f'FROM "{SCHEMA}".{iv.LOADS_TABLE}'
        ).fetchall()
    return {(r[0], r[1]): r[2:] for r in rows}


def test_a_run_writes_quotes_expiries_and_registry_together(db, clean):
    _store_snapshot(db)
    written = run_source(db, _IV(), Window(start=DAY, end=DAY))

    assert written == _count(db, "chain_iv") > 0
    assert _count(db, iv.EXPIRIES_TABLE) == len(set(map(tuple, spx_chain()[["expiry", "root"]].values)))
    loads = _loads(db)
    assert list(loads) == [("^SPX", DAY)]
    _, row_count, checksum, version, curve = loads[("^SPX", DAY)]
    assert row_count == written and checksum and version == iv.METHOD_VERSION and curve == "parity"


def test_a_routine_run_recomputes_only_the_days_that_changed(db, clean):
    other = DAY - datetime.timedelta(days=1)
    _store_snapshot(db, DAY)
    _store_snapshot(db, other)
    source = _IV()
    window = Window(start=other, end=DAY)
    run_source(db, source, window)
    before = _loads(db)

    with db.connect() as conn:
        assert source.days_to_compute(conn, window) == []
    _store_snapshot(db, DAY)  # a re-run of the snapshot
    with db.connect() as conn:
        assert source.days_to_compute(conn, window) == [DAY]
        assert source.days_to_compute(conn, Window.everything()) == [other, DAY]
    assert f"1 day(s) to compute over {window}\n  {DAY}" in source.plan(Database(read_only(db.dsn)), window)

    run_source(db, source, window)
    after = _loads(db)
    assert after[("^SPX", other)] == before[("^SPX", other)]
    assert after[("^SPX", DAY)][0] > before[("^SPX", DAY)][0]
    assert after[("^SPX", DAY)][2] == before[("^SPX", DAY)][2]  # same quotes, same checksum


def test_another_method_version_is_recomputed(db, clean, monkeypatch):
    _store_snapshot(db)
    source = _IV()
    run_source(db, source, Window(start=DAY, end=DAY))
    monkeypatch.setattr(iv, "METHOD_VERSION", iv.METHOD_VERSION + 1)
    with db.connect() as conn:
        assert source.days_to_compute(conn, Window(start=DAY, end=DAY)) == [DAY]
    run_source(db, source, Window(start=DAY, end=DAY))
    assert _loads(db)[("^SPX", DAY)][3] == iv.METHOD_VERSION
    assert _count(db, "chain_iv", f"WHERE method_version <> {iv.METHOD_VERSION}") == 0


def test_a_ticker_no_longer_computed_loses_its_rows(db, clean):
    """When a recomputation keeps no quote of a ticker, the earlier rows go:
    the three tables always describe one computation."""
    _store_snapshot(db)
    source = _IV()
    run_source(db, source, Window(start=DAY, end=DAY))
    assert _count(db, "chain_iv") > 0

    # The same day, now with a chain of a single root nobody can settle,
    # next to a second ticker that is still computed.
    spx = spx_chain()
    unknown = spx[spx["root"] == "SPX"].assign(root="SPXZ")
    xsp = spx[spx["root"] == "SPX"].assign(ticker="^XSP")
    _store_snapshot(db, chain=pd.concat([unknown, xsp], ignore_index=True))
    with pytest.raises(RuntimeError, match=r"\^SPX"):
        run_source(db, source, Window(start=DAY, end=DAY))

    assert _count(db, "chain_iv", "WHERE ticker = '^SPX'") == 0
    # Unusable, so unregistered: no empty load for a consumer to trust (#36).
    assert ("^SPX", DAY) not in _loads(db)
    assert ("^XSP", DAY) in _loads(db) and _count(db, "chain_iv", "WHERE ticker = '^XSP'") > 0
    assert _count(db, iv.EXPIRIES_TABLE, "WHERE ticker = '^SPX' AND rejection_reason = 'unknown_root'") > 0


def _dividends(db):
    with db.connect() as conn:
        return conn.execute(
            f'SELECT ticker, date, ex_date, amount, projected, ttm, method_version '
            f'FROM "{SCHEMA}".{iv.DIVIDENDS_TABLE} ORDER BY ticker, ex_date'
        ).fetchall()


def test_the_dividend_schedule_is_written_with_the_day_and_idempotently(db, clean, monkeypatch):
    """#41: the schedule SPY's forwards were built from, written with its
    quotes and registered; a re-run of the day leaves the same rows."""
    monkeypatch.setattr(iv, "_closes", lambda conn, tickers, session: {"^GSPC": SPOT, "SPY": SPY_SPOT})
    monkeypatch.setattr(iv, "_dividend_history", lambda conn, tickers, day: {"SPY": SPY_DIVIDENDS})
    _store_snapshot(db, chain=pd.concat([spx_chain(), spy_chain(expiries=(datetime.date(2027, 6, 17),))],
                                        ignore_index=True))
    source = _IV()
    run_source(db, source, Window(start=DAY, end=DAY))

    stored = _dividends(db)
    assert {r[0] for r in stored} == {"SPY"} and len(stored) == 2  # 2026-12-18, 2027-03-19
    assert all(r[4] and r[6] == iv.AMERICAN_METHOD_VERSION for r in stored)
    with db.connect() as conn:
        registry = dict(((r[0], r[1:]) for r in conn.execute(
            f'SELECT ticker, dividend_source, dividend_count FROM "{SCHEMA}".{iv.LOADS_TABLE}')))
    assert registry == {"SPY": ("discrete", 2), "^SPX": (None, None)}

    run_source(db, source, Window.everything())
    assert _dividends(db) == stored


def test_dividends_are_read_as_known_on_the_session_in_its_shares(db, clean):
    """#87: a day computed again later must not see the dividends detached
    since, nor a later split; a split before it restates the older amounts."""
    with db.connect() as conn:
        conn.execute(f'CREATE SCHEMA "{SCHEMA}"')
        conn.execute(f'CREATE TABLE "{SCHEMA}".dividends (ticker TEXT, ex_date DATE, amount DOUBLE PRECISION)')
        conn.execute(f'CREATE TABLE "{SCHEMA}".splits (ticker TEXT, date DATE, ratio DOUBLE PRECISION)')
        conn.execute(f"INSERT INTO \"{SCHEMA}\".dividends VALUES ('X', '2026-03-10', 4.0), ('X', '2026-06-10', 1.0), "
                     "('X', '2026-11-25', 1.1), ('X', '2026-12-04', 9.0), ('Y', '2026-06-10', 2.0)")
        conn.execute(f"INSERT INTO \"{SCHEMA}\".splits VALUES ('X', '2026-06-10', 4.0), ('X', '2026-12-01', 10.0)")
        history = iv._dividend_history(conn, ["X", "Y"], DAY, SCHEMA)
    assert list(history["X"]["amount"]) == [1.0, 1.0, 1.1]
    assert list(history["Y"]["amount"]) == [2.0]


def test_an_older_registry_gains_the_dividend_columns(db, clean):
    with db.connect() as conn:
        conn.execute(f'CREATE SCHEMA "{SCHEMA}"')
        conn.execute(f'CREATE TABLE "{SCHEMA}".{iv.LOADS_TABLE} (ticker TEXT NOT NULL, date DATE NOT NULL, '
                     f'loaded_at TIMESTAMPTZ NOT NULL, row_count INTEGER NOT NULL, checksum TEXT, '
                     f'method_version INTEGER NOT NULL, valuation_time TIMESTAMPTZ, curve_source TEXT, '
                     f'curve_date DATE, spot_date DATE, dividend_date DATE, PRIMARY KEY (ticker, date))')
    _store_snapshot(db)
    run_source(db, _IV(), Window(start=DAY, end=DAY))
    assert _count(db, iv.LOADS_TABLE, "WHERE dividend_source IS NULL AND dividend_count IS NULL") == 1


def _one_sided(chain):
    """Yahoo's index chain after the CBOE close: bid = ask = 0 (#36)."""
    return chain.assign(bid=0.0, ask=0.0)


def test_an_unusable_ticker_fails_the_run_only_on_its_latest_day(db, clean):
    older = DAY - datetime.timedelta(days=1)
    _store_snapshot(db, older, chain=_one_sided(spx_chain()))
    _store_snapshot(db, DAY)
    source = _IV()
    # The older day alone is broken: logged, unregistered, the run succeeds.
    run_source(db, source, Window(start=older, end=DAY))
    assert list(_loads(db)) == [("^SPX", DAY)]

    # The older day alone, recomputed (its ticker is unregistered): still no failure.
    with db.connect() as conn:
        assert source.days_to_compute(conn, Window(start=older, end=DAY)) == [older]
    run_source(db, source, Window(start=older, end=DAY))

    # The latest day breaks too: every day is still written, then the run fails.
    _store_snapshot(db, DAY, chain=_one_sided(spx_chain()))
    with pytest.raises(RuntimeError, match=str(DAY)):
        run_source(db, source, Window(start=older, end=DAY))
    assert _loads(db) == {}
    assert _count(db, "chain_iv") == 0
    assert _count(db, iv.EXPIRIES_TABLE, f"WHERE date = '{DAY}'") > 0  # the reasons stay


def test_a_holiday_snapshot_is_compared_with_the_previous_session(db, clean):
    # Thanksgiving (2026-11-26) holds the 2026-11-25 session's quotes: unchanged
    # from the 2026-11-25 snapshot, yet not stale (#34).
    before, session, holiday = DAY - datetime.timedelta(days=1), DAY, DAY + datetime.timedelta(days=1)
    traded = pd.Timestamp("2026-11-25T18:00Z")  # during the 2026-11-25 session
    for day in (before, session, holiday):
        chain = spx_chain().assign(date=day)
        chain["contract_symbol"] = None
        chain["last_trade_date"] = traded
        for column in ("last_price", "implied_volatility"):
            chain[column] = None
        chain["volume"] = 0
        chain["open_interest"] = 0
        source = _Chain()
        db.ensure_table(source.table, source.write_mode, companions=source.ensure_companions)
        db.write(source.table, chain, source.write_mode, after_write=source.after_write)

    with db.connect() as conn:
        on_session = iv.load_inputs(conn, session, SCHEMA).stale
        on_holiday = iv.load_inputs(conn, holiday, SCHEMA).stale
    # Traded since the 2026-11-24 close: not stale on the session...
    assert not on_session.any()
    # ...nor on the holiday, which is compared with 2026-11-24 too, not with
    # the identical 2026-11-25 snapshot (whose close came after the trade).
    assert not on_holiday.any()


def _store_index_history(db, day, loaded_at):
    """^SPX's end-of-day chain of `day` in chain_history, as the loader
    registers it."""
    chain = spx_chain()
    with db.connect() as conn:
        conn.execute(f'CREATE TABLE IF NOT EXISTS "{SCHEMA}".chain_history (source TEXT, date DATE, ticker TEXT, '
                     'expiry DATE, root TEXT, option_type TEXT, strike DOUBLE PRECISION, bid DOUBLE PRECISION, '
                     'ask DOUBLE PRECISION)')
        conn.execute(f'CREATE TABLE IF NOT EXISTS "{SCHEMA}".chain_history_loads (source TEXT, date DATE, '
                     'ticker TEXT, loaded_at TIMESTAMPTZ)')
        with conn.cursor() as cur:
            cur.executemany(
                f'INSERT INTO "{SCHEMA}".chain_history VALUES (\'thetadata\', %s, \'^SPX\', %s, %s, %s, %s, %s, %s)',
                [(day, r.expiry, r.root, r.option_type, r.strike, r.bid, r.ask) for r in chain.itertuples()])
        conn.execute(f"INSERT INTO \"{SCHEMA}\".chain_history_loads VALUES ('thetadata', %s, '^SPX', %s)",
                     (day, loaded_at))


def test_a_day_on_fred_is_redone_once_its_index_chains_are_stored(db, clean, monkeypatch):
    """#93: the holiday's snapshot reads the previous session's chains, and
    each day is redone once, not at every run."""
    holiday = DAY + datetime.timedelta(days=1)  # Thanksgiving 2026
    assert iv.valuation_time(holiday) == iv.valuation_time(DAY)
    monkeypatch.setattr(iv, "_closes", lambda conn, tickers, session: {"SPY": SPY_SPOT})
    monkeypatch.setattr(iv, "_dividend_history", lambda conn, tickers, session: {"SPY": SPY_DIVIDENDS})
    monkeypatch.setattr(iv, "_fred", lambda conn, day: {"SOFR": (DAY, 3.94), "DGS1": (DAY, 4.59)})
    spy = spy_chain(expiries=(datetime.date(2027, 1, 15),))
    _store_snapshot(db, DAY, spy)
    _store_snapshot(db, holiday, spy)
    source, window = _IV(), Window(start=DAY, end=holiday)
    run_source(db, source, window)
    assert {load[4] for load in _loads(db).values()} == {"fred"}
    with db.connect() as conn:
        assert source.days_to_compute(conn, window) == []

    now = datetime.datetime.now(datetime.timezone.utc)
    _store_index_history(db, DAY, now)
    with db.connect() as conn:
        assert source.days_to_compute(conn, window) == [DAY, holiday]
    run_source(db, source, window)
    loads = _loads(db)
    assert set(loads) == {("SPY", DAY), ("SPY", holiday)} and {load[4] for load in loads.values()} == {"parity_history"}
    assert _count(db, "chain_iv", f"WHERE flags & {int(iv.Flag.RATE_FALLBACK)} <> 0") == 0
    with db.connect() as conn:
        assert source.days_to_compute(conn, window) == []


def test_the_fallback_curve_reads_only_what_was_published_by_the_close(db, clean, monkeypatch):
    """#131: on a session, a holiday's snapshot (the session's quotes) and
    Columbus Day, whatever FRED was loaded with since."""
    first, days = datetime.date(2026, 10, 1), 60
    with db.connect() as conn:
        conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{SCHEMA}"')
        conn.execute(f'CREATE TABLE "{SCHEMA}".fred (series_id TEXT, date DATE, value DOUBLE PRECISION)')
        for i in range(days):
            day = first + datetime.timedelta(days=i)
            if day.weekday() < 5:
                conn.execute(f'INSERT INTO "{SCHEMA}".fred VALUES (\'SOFR\', %s, 4), (\'DGS1\', %s, 4)', (day, day))
    monkeypatch.setattr(iv, "FRED_TABLE", f"{SCHEMA}.fred")
    columbus, thursday = datetime.date(2026, 10, 12), datetime.date(2026, 10, 8)
    holiday, eve = DAY + datetime.timedelta(days=1), DAY - datetime.timedelta(days=1)
    for day, dated in ((DAY, eve), (holiday, eve), (columbus, thursday)):
        _store_snapshot(db, day)
        with db.connect() as conn:
            fred = iv.load_inputs(conn, day, SCHEMA).fred
        assert {series: value[0] for series, value in fred.items()} == {"SOFR": dated, "DGS1": dated}


def test_the_day_count_of_the_curve_makes_an_etf_s_day_due_again(db, clean, monkeypatch):
    """#111: the ETFs read the index's curve, so a day of an ETF alone, stored
    by the version before the change (6), is recomputed too, by a routine run."""
    monkeypatch.setattr(iv, "_closes", lambda conn, tickers, session: {"SPY": SPY_SPOT})
    monkeypatch.setattr(iv, "_dividend_history", lambda conn, tickers, day: {"SPY": SPY_DIVIDENDS})
    monkeypatch.setattr(iv, "_index_history", lambda *_: spx_chain())
    _store_snapshot(db, chain=spy_chain(expiries=(datetime.date(2027, 1, 15),)))
    source, window = _IV(), Window(start=DAY, end=DAY)
    with monkeypatch.context() as before:
        before.setattr(iv, "METHOD_VERSION", 7)
        before.setattr(iv, "AMERICAN_METHOD_VERSION", 6)
        run_source(db, source, window)
    with db.connect() as conn:
        assert source.days_to_compute(conn, window) == [DAY]
    run_source(db, source, window)
    assert _loads(db)[("SPY", DAY)][3] == iv.METHOD_VERSION
    with db.connect() as conn:
        assert source.days_to_compute(conn, window) == []


def test_a_day_without_quotes_may_be_the_first_after_a_column_is_added(db, clean):
    """#111: a day that keeps no quote is written apart, before the tables get
    the columns of the new version."""
    _store_snapshot(db)
    source, window = _IV(), Window(start=DAY, end=DAY)
    run_source(db, source, window)
    with db.connect() as conn:
        conn.execute(f'ALTER TABLE "{SCHEMA}".{iv.EXPIRIES_TABLE} DROP COLUMN discount_ttm, DROP COLUMN carry_ttm')
    unknown = spx_chain()
    _store_snapshot(db, chain=unknown[unknown["root"] == "SPX"].assign(root="SPXZ"))
    with pytest.raises(RuntimeError, match=r"\^SPX"):  # unusable, as before
        run_source(db, source, window)
    assert _count(db, "chain_iv") == 0 and _loads(db) == {}
    assert _count(db, iv.EXPIRIES_TABLE, "WHERE rejection_reason = 'unknown_root' AND discount_ttm IS NULL") > 0
