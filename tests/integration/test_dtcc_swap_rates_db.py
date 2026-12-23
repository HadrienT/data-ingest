"""dtcc-swap-rates against a real Postgres, on synthetic files: a dry run
cannot write, a run limited to the euro curves does not touch a dollar row,
and an interrupted run is completed by running it again (#123)."""

import dataclasses
from datetime import date

import pandas as pd
import psycopg
import pytest
from synthetic_dtcc import ESTR, EURIBOR, USD, Bucket, swaps

from data_ingest import cli
from data_ingest.config import dsn
from data_ingest.core.database import Database, read_only
from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.sources import _dtcc_common as dtcc
from data_ingest.sources.dtcc_swap_rates import DtccSwapRates

pytestmark = pytest.mark.postgres

SCHEMA = "test_dtcc_swap_rates"
SUN, MON, TUE, WED, THU = (date(2025, 6, d) for d in (1, 2, 3, 4, 5))
WINDOW = Window(start=MON, end=WED)
RANGE = ["--since", str(MON), "--until", str(WED)]


class _SwapRates(DtccSwapRates):
    table = dataclasses.replace(DtccSwapRates.table, schema=SCHEMA)


@pytest.fixture(scope="module")
def db():
    try:
        with psycopg.connect(dsn(), connect_timeout=3):
            pass
    except Exception as exc:
        pytest.skip(f"No Postgres reachable at {dsn()}: {exc}")
    return Database(dsn())


@pytest.fixture
def bucket(db, monkeypatch):
    """Three days of the three curves, and an empty schema."""
    bucket = Bucket({day: [*swaps(day, USD, 5, 0.031, 0.032, 0.033), *swaps(day, ESTR, 5, 0.011, 0.012, 0.013),
                           *swaps(day, EURIBOR, 10, 0.024, 0.025, 0.026)] for day in (MON, TUE, WED)})
    monkeypatch.setattr(dtcc.requests, "get", bucket)
    monkeypatch.setattr(cli, "get_source", lambda name: _SwapRates())
    dtcc.download_day.cache_clear()
    with db.connect() as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE')
    yield bucket
    dtcc.download_day.cache_clear()
    with db.connect() as conn:
        conn.execute(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE')


def _stored(db):
    """Every row, with the transaction that wrote it: a row written again
    with the same values changes too."""
    with db.connect() as conn:
        return conn.execute(f'SELECT xmin::text, * FROM "{SCHEMA}".dtcc_swap_rates ORDER BY date, product, tenor_years').fetchall()


def _values(db):
    return [row[1:] for row in _stored(db)]


def _run(*argv):
    return cli.main(["run", "dtcc-swap-rates", *RANGE, *argv])


def test_a_dry_run_compares_with_the_stored_rows_and_leaves_them(db, bucket, capsys):
    """Stored: the dollar curve, one rate a basis point off, a euro tenor the
    files no longer give, and the day before and the day after the range,
    which are none of the dry run's business."""
    run_source(db, _SwapRates().only([USD]), WINDOW)
    with db.connect() as conn:
        conn.execute(f'UPDATE "{SCHEMA}".dtcc_swap_rates SET rate = rate + 0.0001 WHERE date = %s', (TUE,))
        for day, product, currency in ((WED, EURIBOR, "EUR"), (SUN, USD, "USD"), (THU, USD, "USD"),
                                       (SUN, ESTR, "EUR"), (THU, ESTR, "EUR")):
            conn.execute(f'INSERT INTO "{SCHEMA}".dtcc_swap_rates VALUES (%s, %s, %s, 30, 0.03, 0.03, 0.03, 4)',
                         (day, product, currency))
    before = _stored(db)

    assert _run("--dry-run") == 0
    said = {line[:19].strip(): line[19:].split(None, 4) for line in capsys.readouterr().out.splitlines()}
    assert said[USD] == ["0", "2", "1", "0", "1.0000 bp"]
    assert said[ESTR] == ["3", "0", "0", "0", "none"]
    assert said[EURIBOR] == ["3", "0", "0", "1", "none"]
    assert _stored(db) == before


def test_a_dry_run_creates_no_table(db, bucket, capsys):
    assert _run("--dry-run") == 0
    assert "3          0          0            0  none" in capsys.readouterr().out
    with db.connect() as conn:
        assert conn.execute("SELECT to_regnamespace(%s)", (SCHEMA,)).fetchone()[0] is None


def test_postgres_refuses_a_dry_run_that_tries_to_write(db, bucket, monkeypatch):
    """Not writing does not rest on the source: one whose plan runs for real
    fails, and nothing is stored."""
    run_source(db, _SwapRates().only([USD]), WINDOW)
    before = _stored(db)
    refused = []

    def writes(self, dry_db, window):
        for attempt in (lambda: run_source(dry_db, self, window),
                        lambda: dry_db.write(self.table, self.fetch(window), self.write_mode)):
            with pytest.raises(psycopg.errors.ReadOnlySqlTransaction) as error:
                attempt()
            refused.append(error.value)
        raise refused[0]

    monkeypatch.setattr(_SwapRates, "plan", writes)
    assert _run("--dry-run") == 1
    assert len(refused) == 2 and _stored(db) == before
    # A connection of its own, from the same string, is held to it as well.
    with psycopg.connect(read_only(dsn()), autocommit=True) as conn:
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            conn.execute(f'DELETE FROM "{SCHEMA}".dtcc_swap_rates')


def test_a_run_of_the_euro_curves_does_not_touch_a_dollar_row(db, bucket):
    run_source(db, _SwapRates().only([USD]), WINDOW)
    dollar = _stored(db)
    # The files now give another dollar rate: a run of every product would
    # replace the stored one.
    bucket.files = {day: [(*row[:5], row[5] + 0.01, *row[6:]) for row in rows] for day, rows in bucket.files.items()}
    dtcc.download_day.cache_clear()

    assert _run("--product", ESTR, "--product", EURIBOR) == 0
    stored = _stored(db)
    assert [row for row in stored if row[2] == USD] == dollar
    assert [(row[1], row[2], row[4]) for row in stored if row[2] != USD] \
        == [(day, *curve) for day in (MON, TUE, WED) for curve in ((EURIBOR, 10), (ESTR, 5))]


def test_an_interrupted_run_keeps_its_days_and_is_completed_by_running_it_again(db, bucket):
    whole, bucket.files[WED] = bucket.files[WED], 500
    assert _run() == 1
    assert {row[0] for row in _values(db)} == {MON, TUE}

    bucket.files[WED] = whole
    assert _run() == 0
    completed = _values(db)
    assert pd.DataFrame(completed).groupby(0).size().to_dict() == {MON: 3, TUE: 3, WED: 3}
    # Once more changes no value and adds no row.
    assert _run() == 0
    assert _values(db) == completed
