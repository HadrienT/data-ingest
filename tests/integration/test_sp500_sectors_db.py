"""sp500-sectors against a real Postgres: a run replaces each scheme as a
whole, and the query of the module's docstring gives one sector per member.

The table lives in a test schema, dropped afterwards."""

import dataclasses
from datetime import date

import pandas as pd
import psycopg
import pytest

from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.sources import sp500_membership, sp500_sectors

pytestmark = pytest.mark.postgres

SCHEMA = "test_sp500_sectors"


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


class _Sectors(sp500_sectors.SP500Sectors):
    table = dataclasses.replace(sp500_sectors.SP500Sectors.table, schema=SCHEMA)
    dropped = 0

    def fetch(self, window):
        return super().fetch(window).iloc[self.dropped:]


def test_a_run_leaves_no_row_of_the_previous_file(db):
    source = _Sectors()
    rows = run_source(db, source, Window.recent(0))
    assert rows == len(sp500_sectors.load())
    source.dropped = 3
    run_source(db, source, Window.recent(0))
    assert db.row_count(source.table) == rows - 3


def test_a_run_without_the_gics_file_keeps_the_gics_rows(db, mocker, tmp_path):
    """The gics file is only on the server: a run that does not find it must
    not empty the scheme."""
    sic = sp500_sectors.read(sp500_sectors.SIC_FILE)
    gics = sic.head(5).assign(scheme="gics")
    mocker.patch.object(sp500_sectors, "load", return_value=pd.concat([sic, gics]))
    run_source(db, _Sectors(), Window.recent(0))
    mocker.patch.object(sp500_sectors, "load", return_value=sic)
    source = _Sectors()
    run_source(db, source, Window.recent(0))
    assert db.row_count(source.table) == len(sic) + 5


@pytest.mark.skipif(not sp500_sectors.GICS_FILE.exists(), reason="the gics file is not published")
def test_the_sector_of_each_member_on_a_day(db):
    run_source(db, _Sectors(), Window.recent(0))
    stays = sp500_membership.load()
    for day, sector in [(date(2018, 9, 21), "Information Technology"), (date(2018, 9, 24), "Communication Services")]:
        with db.connect() as conn:
            found = conn.execute(
                f"SELECT ticker, sector FROM {SCHEMA}.sp500_sectors WHERE scheme = 'gics' "
                "AND valid_from <= %(d)s AND (valid_to IS NULL OR valid_to > %(d)s)", {"d": day}).fetchall()
        assert len(found) == len(dict(found)) and set(dict(found)) == sp500_membership.members_on(stays, day)
        assert dict(found)["GOOGL"] == sector
