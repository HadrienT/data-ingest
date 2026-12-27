"""borrow-fees over three files: a later one replaces the session's rows, and
a stock that leaves the file reads as without supply, since it was there."""

import dataclasses
from datetime import date, datetime

import psycopg
import pytest

from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.sources import borrow_fees
from data_ingest.sources.borrow_fees import NEW_YORK, BorrowFees

pytestmark = pytest.mark.postgres

SCHEMA = "test_borrow_fees"


@pytest.fixture
def db():
    try:
        with psycopg.connect(dsn(), connect_timeout=3):
            pass
    except Exception as exc:
        pytest.skip(f"No Postgres reachable at {dsn()}: {exc}")
    database = Database(dsn())

    def drop():
        with database.connect() as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE')

    drop()
    yield database
    drop()


class Fees(BorrowFees):
    table = dataclasses.replace(BorrowFees.table, schema=SCHEMA)

    def tickers(self):
        return ["AAA", "BBB", "CCC"]


def _file(stamp, **fees):
    lines = [f"{symbol}|USD|{symbol} INC|{n}|XX|1.0000|{fee}|1000|" for n, (symbol, fee) in enumerate(fees.items(), 1)]
    return "\n".join([f"#BOF|{stamp}", "#SYM|CUR|NAME|CON|ISIN|REBATERATE|FEERATE|AVAILABLE|", *lines, f"#EOF|{len(lines)}"])


def test_the_later_file_wins_and_a_stock_that_leaves_has_no_supply(db, monkeypatch):
    monkeypatch.setattr(borrow_fees, "MIN_FOUND", 0)

    def run(content, *now):
        run_source(db, Fees(get=lambda url: content, now=lambda: datetime(*now, tzinfo=NEW_YORK)), Window.recent(0))

    run(_file("2026.12.21|18:00:00", AAA="0.2500", BBB="0.3000"), 2026, 12, 21, 18, 5)
    run(_file("2026.12.22|09:00:00", AAA="0.2600", BBB="NA"), 2026, 12, 22, 9, 5)
    run(_file("2026.12.22|18:00:00", AAA="0.2700"), 2026, 12, 22, 18, 5)
    with db.connect() as conn:
        rows = conn.execute(f"SELECT date, ticker, status, fee_rate::text FROM {SCHEMA}.borrow_fees ORDER BY 1, 2").fetchall()
    assert rows == [
        (date(2026, 12, 22), "AAA", "available", "0.2600"),
        (date(2026, 12, 22), "BBB", "fee_unpublished", None),
        (date(2026, 12, 22), "CCC", "not_covered", None),
        (date(2026, 12, 23), "AAA", "available", "0.2700"),
        (date(2026, 12, 23), "BBB", "no_supply", None),
        (date(2026, 12, 23), "CCC", "not_covered", None),
    ]
