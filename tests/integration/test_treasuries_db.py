"""Treasury prices in Postgres: a day is written on its own, and the
end-of-day price that comes later fills the row already there."""

import dataclasses
from datetime import date

import psycopg
import pytest

from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.sources import treasury_prices
from data_ingest.sources.treasury_prices import TreasuryPrices

pytestmark = pytest.mark.postgres

THURSDAY, FRIDAY, MONDAY = date(2026, 12, 17), date(2026, 12, 18), date(2026, 12, 21)
LINE = "91282CAA2,MARKET BASED NOTE,0.0425,12/31/2028,,100.500000,{sell},{eod}\n"


class Files:
    def __init__(self, files):
        self.files = files

    def day(self, day):
        found = self.files.get(day, "")
        if isinstance(found, Exception):
            raise found
        return found


class Trial(TreasuryPrices):
    """The source, on a table of its own."""

    table = dataclasses.replace(TreasuryPrices.table, schema="test_treasuries")


@pytest.fixture(scope="module")
def db():
    try:
        with psycopg.connect(dsn(), connect_timeout=3):
            pass
    except Exception as exc:
        pytest.skip(f"No Postgres reachable at {dsn()}: {exc}")
    yield Database(dsn())
    with Database(dsn()).connect() as conn:
        conn.execute("DROP SCHEMA IF EXISTS test_treasuries CASCADE")


def stored(db):
    with db.connect() as conn:
        return conn.execute("SELECT date, sell, end_of_day FROM test_treasuries.treasury_prices ORDER BY date").fetchall()


def test_a_later_run_fills_the_end_of_day_price_and_a_failed_one_keeps_its_days(db, monkeypatch):
    first = {THURSDAY: LINE.format(sell="100.4", eod="100.3"), FRIDAY: LINE.format(sell="100.5", eod="0.000000")}
    monkeypatch.setattr(treasury_prices, "FedInvest", lambda: Files(first))
    assert run_source(db, Trial(), Window(start=THURSDAY, end=FRIDAY)) == 2
    assert stored(db) == [(THURSDAY, 100.4, 100.3), (FRIDAY, 100.5, None)]

    # Monday is unreadable: Friday, read before it, is written all the same.
    later = {FRIDAY: LINE.format(sell="100.5", eod="100.6"), MONDAY: ValueError("cut short")}
    monkeypatch.setattr(treasury_prices, "FedInvest", lambda: Files(later))
    with pytest.raises(ValueError, match="cut short"):
        run_source(db, Trial(), Window(start=FRIDAY, end=MONDAY))
    assert stored(db) == [(THURSDAY, 100.4, 100.3), (FRIDAY, 100.5, 100.6)]
