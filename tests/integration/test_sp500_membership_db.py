"""A stay withdrawn from the membership file leaves the three tables keyed on
it (#109). Every table lives in a test schema, dropped afterwards."""

import dataclasses

import pandas as pd
import psycopg
import pytest

from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.sources import sp500_membership
from data_ingest.sources.sp500_ciks import Sp500Ciks, load_ciks
from data_ingest.sources.sp500_delistings import Sp500Delistings
from data_ingest.sources.sp500_membership import SP500Membership

pytestmark = pytest.mark.postgres

SCHEMA = "test_sp500_membership"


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


def _in_test_schema(source, frame):
    class Fixed(source):
        table = dataclasses.replace(source.table, schema=SCHEMA)

        def fetch(self, window):
            return frame

    return Fixed()


def _tickers(db, source):
    with db.connect() as conn:
        return {t for (t,) in conn.execute(f"SELECT ticker FROM {source.table.qualified}")}


def test_a_withdrawn_stay_leaves_every_table_at_the_next_run(db):
    stays, ciks = sp500_membership.load(), load_ciks()
    false_stay = stays[stays["ticker"] == "CCE"].assign(ticker="CCEP")
    ended = pd.DataFrame(
        [("CCE", *stays.loc[stays["ticker"] == "CCE", ["date_added", "date_removed"]].iloc[0], "delisted"),
         ("CCEP", *false_stay[["date_added", "date_removed"]].iloc[0], "delisted")],
        columns=["ticker", "date_added", "date_removed", "status"],
    ).reindex(columns=Sp500Delistings.table.column_names).astype(object).where(lambda f: f.notna(), None)
    before = {
        SP500Membership: pd.concat([stays, false_stay]),
        Sp500Ciks: pd.concat([ciks, ciks[ciks["ticker"] == "CCE"].assign(ticker="CCEP")]),
        Sp500Delistings: ended,
    }
    for source, frame in before.items():
        old = _in_test_schema(source, frame)
        db.ensure_table(old.table, old.write_mode)
        db.write(old.table, frame, old.write_mode)
        assert "CCEP" in _tickers(db, old)

    after = {SP500Membership: stays, Sp500Ciks: ciks, Sp500Delistings: ended[ended["ticker"] == "CCE"]}
    for source, frame in after.items():
        new = _in_test_schema(source, frame)
        run_source(db, new, Window.recent(0))
        assert _tickers(db, new) == set(frame["ticker"])
