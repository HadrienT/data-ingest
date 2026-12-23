"""Backfilling some of the curves of dtcc-swap-rates over a range of days
(#123): the choice of products, what is said of every day, and the comparison
a dry run makes. On synthetic files; what is written, and that a dry run
writes nothing, is in tests/integration/test_dtcc_swap_rates_db.py."""

import logging
from datetime import date

import pytest
from psycopg.conninfo import conninfo_to_dict
from synthetic_dtcc import ESTR, EURIBOR, USD, Bucket, swaps

from data_ingest import cli
from data_ingest.core.database import read_only
from data_ingest.core.source import Window
from data_ingest.registry import get_source
from data_ingest.sources import _dtcc_common as dtcc
from data_ingest.sources.dtcc_swap_rates import DaysRead, DtccSwapRates, compare

FRI, SAT, SUN, MON, TUE = (date(2025, 6, d) for d in (6, 7, 8, 9, 10))
WINDOW = Window(start=FRI, end=TUE)


def full_day(day):
    return [*swaps(day, USD, 5, 0.031, 0.032, 0.033), *swaps(day, ESTR, 5, 0.011, 0.012, 0.013),
            *swaps(day, EURIBOR, 5, 0.021, 0.022, 0.023), *swaps(day, EURIBOR, 10, 0.024, 0.025, 0.026)]


@pytest.fixture
def bucket(monkeypatch):
    """A week-end: Friday complete, two late euro trades on Saturday (one
    short of a rate), Sunday never published, Monday in cold storage, no euro
    swap on Tuesday."""
    bucket = Bucket({FRI: full_day(FRI), SAT: swaps(SAT, ESTR, 5, 0.011, 0.012), MON: "InvalidObjectState",
                     TUE: swaps(TUE, USD, 5, 0.031, 0.032, 0.033)})
    monkeypatch.setattr(dtcc.requests, "get", bucket)
    dtcc.download_day.cache_clear()
    yield bucket
    dtcc.download_day.cache_clear()


# ── the choice of products ───────────────────────────────────────────────────


def test_a_run_limited_to_the_euro_curves_gives_no_dollar_row(bucket):
    euro = DtccSwapRates().only([ESTR, EURIBOR])
    frames = [f for f in euro.frames(None, WINDOW) if not f.empty]
    assert [set(f["product"]) for f in frames] == [{ESTR, EURIBOR}]
    # The scheduled run is not limited, and the choice does not leak into it.
    assert set(DtccSwapRates().fetch(WINDOW)["product"]) == {USD, ESTR, EURIBOR}


@pytest.mark.parametrize("argv, said", [
    (["run", "dtcc-swap-rates", "--product", "NA/Swap OIS GBP"], "no product 'NA/Swap OIS GBP'"),
    # The dollar curve is not written because the euro one was also named.
    (["run", "dtcc-swap-rates", "--product", ESTR, "--product", "EURIBOR"], "no product 'EURIBOR'"),
    (["run", "fred-macro", "--product", ESTR], "fred-macro has no products to choose from"),
])
def test_a_product_the_source_does_not_have_stops_the_command_before_any_run(monkeypatch, caplog, argv, said):
    monkeypatch.setattr(cli, "run_source", lambda *_: pytest.fail("ran"))
    monkeypatch.setattr(cli, "routine_window", lambda *_: pytest.fail("ran"))
    with caplog.at_level(logging.ERROR):
        assert cli.main(argv) == 2
    assert said in caplog.text


def test_the_command_line_passes_the_range_and_the_products(monkeypatch):
    ran = []
    monkeypatch.setattr(cli, "run_source", lambda db, source, window: ran.append((source.products, window)))
    assert cli.main(["run", "dtcc-swap-rates", "--since", "2025-06-02", "--until", "2025-06-13",
                     "--product", EURIBOR, "--product", ESTR]) == 0
    assert ran == [((ESTR, EURIBOR), Window(start=date(2025, 6, 2), end=date(2025, 6, 13)))]


# ── every day is said ────────────────────────────────────────────────────────


def test_a_day_without_a_file_is_told_from_a_file_without_a_rate(bucket, caplog):
    source, read = DtccSwapRates().only([ESTR, EURIBOR]), DaysRead((ESTR, EURIBOR))
    with caplog.at_level(logging.INFO):
        list(source._read(WINDOW, read))
    assert read.lines() == [
        "5 day(s) read: 3 with a file, 2 without",
        "  no file: 2025-06-08 (Sun), not published (AccessDenied)",
        "  no file: 2025-06-09 (Mon), in cold storage, no longer downloadable (InvalidObjectState)",
        f"  {ESTR}: rates on 1 day(s); a file but no rate on 1 weekend day(s); "
        "a file but no rate on 1 weekday(s): 2025-06-10",
        f"  {EURIBOR}: rates on 1 day(s); a file but no rate on 1 weekend day(s); "
        "a file but no rate on 1 weekday(s): 2025-06-10",
    ]
    # And in the log as it goes, one line a day: a run of hours that stops
    # leaves what it knew.
    said = [r.getMessage() for r in caplog.records if r.name == "data_ingest.dtcc"]
    assert [day for day in ("06-06", "06-07", "06-08", "06-09", "06-10") if any(f"2025-{day}" in s for s in said)] \
        == ["06-06", "06-07", "06-08", "06-09", "06-10"] and len(said) == 5
    assert f"2025-06-06 (Fri): {ESTR} 1 tenors, {EURIBOR} 2 tenors, from 12 messages" in said[0]
    assert f"2025-06-10 (Tue): {ESTR} 0 tenors, {EURIBOR} 0 tenors, from 3 messages" in said[4]
    # The day that is lost for good is a warning; today's file, which is
    # never there yet, is not.
    assert [r.levelno for r in caplog.records if "2025-06-09" in r.getMessage()] == [logging.WARNING]
    assert [r.levelno for r in caplog.records if "2025-06-08" in r.getMessage()] == [logging.INFO]


def test_the_run_ends_with_the_days_it_could_not_fill(bucket, caplog):
    with caplog.at_level(logging.INFO):
        list(DtccSwapRates().frames(None, WINDOW))
    assert "5 day(s) read: 3 with a file, 2 without" in caplog.text


def test_each_day_is_a_frame_of_its_own_so_a_failure_keeps_the_days_before_it(bucket):
    bucket.files[SUN] = 500
    frames = DtccSwapRates().frames(None, WINDOW)
    assert set(next(frames)["date"]) == {FRI}
    assert next(frames).empty  # Saturday
    with pytest.raises(RuntimeError, match="500"):
        next(frames)
    assert bucket.asked == [FRI, SAT, SUN]  # one request a day, in order


# ── the comparison ───────────────────────────────────────────────────────────


def test_rows_are_counted_as_new_identical_different_or_stored_only():
    row = ("EUR", 0.0220, 0.0215, 0.0225, 40)
    stored = {(FRI, EURIBOR, 5): row, (FRI, EURIBOR, 10): row, (FRI, EURIBOR, 30): row, (FRI, USD, 5): row}
    computed = {(FRI, EURIBOR, 5): row, (FRI, EURIBOR, 10): ("EUR", 0.0221, 0.0215, 0.0222, 41),
                (FRI, EURIBOR, 7): row, (FRI, USD, 5): row, (FRI, ESTR, 5): row}
    lines = compare((USD, ESTR, EURIBOR), stored, computed)
    counts = {line[:19].strip(): line[19:].split(None, 4) for line in lines[:4]}
    assert counts["product"] == ["new", "identical", "different", "stored", "only  largest difference"]
    assert counts[USD] == ["0", "1", "0", "0", "none"]
    assert counts[ESTR] == ["1", "0", "0", "0", "none"]
    # The largest is the upper quartile's three basis points, not the median's one.
    assert counts[EURIBOR] == ["1", "1", "1", "1", "3.0000 bp"]
    assert f"  2025-06-06 {EURIBOR} 10Y: median +1.0000 bp, quartiles +0.0000 and -3.0000 bp, trades 40 -> 41" in lines


def test_the_smallest_change_of_a_rate_or_of_the_trades_is_not_identical():
    row = ("USD", 0.0410, 0.0400, 0.0420, 100)
    for changed in (("USD", 0.0410 + 1e-15, 0.0400, 0.0420, 100), ("USD", 0.0410, 0.0400, 0.0420, 101)):
        line = compare((USD,), {(FRI, USD, 5): row}, {(FRI, USD, 5): changed})[1]
        assert line[len(USD):].split()[:3] == ["0", "0", "1"]


def test_a_long_list_of_changes_is_cut_at_the_largest():
    key = [(date(2025, 6, 2 + n // 15), USD, 1 + n % 15) for n in range(30)]
    stored = {k: ("USD", 0.04, 0.04, 0.04, 9) for k in key}
    computed = {k: ("USD", 0.04 + n * 1e-6, 0.04, 0.04, 9) for n, k in enumerate(key, start=1)}
    lines = compare((USD,), stored, computed)
    listed = [line for line in lines if ": median" in line]
    assert len(listed) == 20 and "+0.3000 bp" in listed[0] and "+0.1100 bp" in listed[-1]
    assert f"  ... and 10 more rows of {USD}" in lines


# ── a dry run connects read-only ─────────────────────────────────────────────


def test_a_dry_run_gets_a_read_only_connection_string_and_a_run_does_not(monkeypatch, capsys):
    monkeypatch.delenv("PGOPTIONS", raising=False)
    given = []
    source = get_source("dtcc-swap-rates")
    monkeypatch.setattr(cli, "get_source", lambda name: source)
    monkeypatch.setattr(source, "plan", lambda db, window: given.append(db.dsn) or "the plan")
    monkeypatch.setattr(cli, "run_source", lambda db, *_: given.append(db.dsn))
    range_ = ["--since", "2025-06-02", "--until", "2025-06-13"]
    assert cli.main(["run", source.name, *range_, "--dry-run"]) == cli.main(["run", source.name, *range_]) == 0
    assert [conninfo_to_dict(d).get("options") for d in given] == ["-c default_transaction_read_only=on", None]
    assert capsys.readouterr().out == "the plan\n"


def test_read_only_keeps_the_other_options_and_has_the_last_word(monkeypatch):
    monkeypatch.setenv("PGOPTIONS", "-c max_parallel_workers_per_gather=0 -c default_transaction_read_only=off")
    given = conninfo_to_dict(read_only("host=h password=p"))
    # Of an option set twice, Postgres keeps the last.
    assert given == {"host": "h", "password": "p", "options":
                     "-c max_parallel_workers_per_gather=0 -c default_transaction_read_only=off "
                     "-c default_transaction_read_only=on"}
