"""bab-factor and tsmom-factor against a real Postgres: each reads its input
tables and writes its own. Every table lives in a test schema, dropped
afterwards."""

import dataclasses
from datetime import date

import numpy as np
import pandas as pd
import psycopg
import pytest

from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.sources.bab_factor import BabFactor
from data_ingest.sources.tsmom_factor import TsmomFactor

pytestmark = pytest.mark.postgres

SCHEMA = "test_replicated_factors"


@pytest.fixture(scope="module")
def db():
    try:
        with psycopg.connect(dsn(), connect_timeout=3):
            pass
    except Exception as exc:
        pytest.skip(f"No Postgres reachable at {dsn()}: {exc}")
    return Database(dsn())


@pytest.fixture(autouse=True)
def clean(db):
    def drop():
        with db.connect() as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE')
    drop()
    with db.connect() as conn:
        conn.execute(f'CREATE SCHEMA "{SCHEMA}"')
    yield
    drop()


class _Bab(BabFactor):
    table = dataclasses.replace(BabFactor.table, schema=SCHEMA)
    prices_table = f"{SCHEMA}.raw_daily"
    dividends_table = f"{SCHEMA}.dividends"
    splits_table = f"{SCHEMA}.splits"
    membership_table = f"{SCHEMA}.sp500_membership"
    fred_table = f"{SCHEMA}.fred_series_latest"


class _Tsmom(TsmomFactor):
    table = dataclasses.replace(TsmomFactor.table, schema=SCHEMA)
    prices_table = f"{SCHEMA}.sp500_daily"
    fx_table = f"{SCHEMA}.ecb_reference_rates"
    fred_table = f"{SCHEMA}.fred_series_latest"


DAYS = pd.bdate_range("2017-01-02", periods=252 * 4)


def _prices(tickers, betas, seed=0):
    rng = np.random.default_rng(seed)
    market = rng.normal(0.0004, 0.01, len(DAYS))
    rows = []
    for ticker, beta in zip(tickers, betas):
        r = market if beta is None else beta * market + rng.normal(0, 0.01, len(DAYS))
        close = 100 * np.cumprod(1 + r)
        rows += [(d.date(), ticker, float(c)) for d, c in zip(DAYS, close)]
    return rows


def _fred(conn, series):
    conn.execute(f"CREATE TABLE {SCHEMA}.fred_series_latest (series_id TEXT, date DATE, value DOUBLE PRECISION)")
    with conn.cursor() as cur:
        cur.executemany(f"INSERT INTO {SCHEMA}.fred_series_latest VALUES (%s, %s, %s)",
                        [(s, d.date(), v) for s, v in series.items() for d in DAYS])


def test_bab_reads_its_inputs_and_writes_monthly_and_daily_rows(db):
    tickers = ["SPY", "A", "B", "C", "D"]
    with db.connect() as conn:
        conn.execute(f"CREATE TABLE {SCHEMA}.raw_daily (date DATE, ticker TEXT, close DOUBLE PRECISION)")
        conn.execute(f"CREATE TABLE {SCHEMA}.dividends (ticker TEXT, ex_date DATE, amount DOUBLE PRECISION)")
        conn.execute(f"CREATE TABLE {SCHEMA}.splits (ticker TEXT, date DATE, ratio DOUBLE PRECISION)")
        conn.execute(f"CREATE TABLE {SCHEMA}.sp500_membership "
                     f"(ticker TEXT, date_added DATE, date_removed DATE, as_of DATE)")
        with conn.cursor() as cur:
            cur.executemany(f"INSERT INTO {SCHEMA}.raw_daily VALUES (%s, %s, %s)",
                            _prices(tickers, [None, 0.5, 0.9, 1.2, 1.6]))
            cur.executemany(f"INSERT INTO {SCHEMA}.sp500_membership VALUES (%s, %s, NULL, %s)",
                            [(t, date(2000, 1, 1), date(2026, 1, 1)) for t in tickers[1:]]
                            # An older refresh's row, which the latest as_of supersedes.
                            + [("OLD", date(2000, 1, 1), date(2025, 1, 1))])
        _fred(conn, {"DTB3": 2.0})
    assert run_source(db, _Bab(), Window.recent(0)) > 0
    with db.connect() as conn:
        rows = dict(conn.execute(f"SELECT frequency, count(*) FROM {SCHEMA}.bab GROUP BY 1").fetchall())
        stocks = conn.execute(f"SELECT DISTINCT stocks FROM {SCHEMA}.bab").fetchall()
    assert rows["monthly"] > 0 and rows["daily"] > rows["monthly"]
    assert stocks == [(4,)]


def test_tsmom_reads_its_inputs_and_writes_instruments_and_aggregates(db):
    with db.connect() as conn:
        conn.execute(f"CREATE TABLE {SCHEMA}.sp500_daily (date DATE, ticker TEXT, close DOUBLE PRECISION)")
        conn.execute(f"CREATE TABLE {SCHEMA}.ecb_reference_rates (currency TEXT, date DATE, value DOUBLE PRECISION)")
        with conn.cursor() as cur:
            cur.executemany(f"INSERT INTO {SCHEMA}.sp500_daily VALUES (%s, %s, %s)",
                            _prices(["^GSPC", "GC=F", "AAPL"], [None, 0.3, 1.0]))
            cur.executemany(f"INSERT INTO {SCHEMA}.ecb_reference_rates VALUES (%s, %s, %s)",
                            [(c, d, p / 100) for d, c, p in _prices(["USD", "JPY"], [0.1, 0.2], seed=1)])
        _fred(conn, {"DTB3": 2.0, "DGS10": 3.0})
    assert run_source(db, _Tsmom(), Window.recent(0)) > 0
    with db.connect() as conn:
        portfolios = {r[0] for r in conn.execute(f"SELECT DISTINCT portfolio FROM {SCHEMA}.tsmom").fetchall()}
        all_count = conn.execute(f"SELECT max(instruments) FROM {SCHEMA}.tsmom WHERE portfolio = 'all'").fetchone()
    assert portfolios == {"sp500", "gold", "eur", "jpy", "ust-10y", "all", "equity", "commodity", "currency", "bond"}
    assert all_count == (5,)
