"""`ingest status` without scanning a large table (#75): what it reads per
kind of source, against a fake database."""

from datetime import date

import pandas as pd
import pytest

from data_ingest.cli import Stored, status_line, stored
from data_ingest.core.database import _plan, _scans, _where
from data_ingest.core.source import Source, Window
from data_ingest.core.spec import Column, Dataset, TableSpec, WriteMode
from data_ingest.registry import get_source


class _Database:
    """Answers the inspection calls and records them."""

    def __init__(self, estimate, exact=None, span=(date(2020, 1, 2), date(2024, 12, 31)), indexed=True):
        self.estimate, self.exact, self.span, self.indexed = estimate, exact, span, indexed
        self.calls = []

    def estimated_rows(self, spec, where=()):
        self.calls.append(("estimated_rows", tuple(where)))
        return self.estimate

    def row_count(self, spec, where=()):
        self.calls.append(("row_count", tuple(where)))
        return self.exact

    def bounds(self, spec, column, where=(), indexed_only=False):
        self.calls.append(("bounds", column, tuple(where), indexed_only))
        if indexed_only and not self.indexed:
            return None
        return self.span


def _source(price_spec, coverage=None, registry=None):
    class Prices(Source):
        name = "prices"
        table = price_spec
        write_mode = WriteMode.UPSERT

        def fetch(self, window: Window) -> pd.DataFrame:
            return pd.DataFrame()

        def stored_rows(self, db):
            return registry

    Prices.coverage = coverage
    return Prices()


def test_a_small_table_is_counted_exactly(price_spec):
    db = _Database(estimate=1_000, exact=1_234)
    result = stored(db, _source(price_spec))
    assert result == Stored(1_234, "counted", date(2020, 1, 2), date(2024, 12, 31))
    assert ("bounds", "date", (), False) in db.calls


def test_a_large_table_is_estimated_and_its_range_read_through_an_index(price_spec):
    db = _Database(estimate=200_000_000)
    result = stored(db, _source(price_spec))
    assert result.rows == 200_000_000 and result.how == "estimated"
    assert not any(call[0] == "row_count" for call in db.calls)
    assert ("bounds", "date", (), True) in db.calls
    assert result.bounded


def test_a_large_table_without_an_index_on_the_date_has_no_range(price_spec):
    result = stored(_Database(estimate=200_000_000, indexed=False), _source(price_spec))
    assert not result.bounded
    assert "? -> ?" in status_line("prices", "p.t", result)


def test_a_slice_of_a_shared_table_is_read_as_the_slice(price_spec):
    db = _Database(estimate=10, exact=7)
    source = _source(price_spec, coverage=(Dataset("prices-a", "date", (("ticker", "A"),)),))
    assert stored(db, source).rows == 7
    assert ("row_count", (("ticker", "A"),)) in db.calls
    assert ("bounds", "date", (("ticker", "A"),), False) in db.calls


def test_a_registry_count_is_used_rather_than_the_table(price_spec):
    db = _Database(estimate=0)
    result = stored(db, _source(price_spec, registry=60_000_000))
    assert (result.rows, result.how) == (60_000_000, "registry")
    assert not any(call[0] in ("row_count", "estimated_rows") for call in db.calls)
    assert ("bounds", "date", (), True) in db.calls


def test_a_table_with_no_date_column_has_no_range():
    spec = TableSpec(schema="s", name="t", columns=(Column("k", "TEXT", nullable=False),), primary_key=("k",))
    db = _Database(estimate=3, exact=3)
    result = stored(db, _source(spec, coverage=()))
    assert (result.rows, result.first, result.last) == (3, None, None)
    assert not any(call[0] == "bounds" for call in db.calls)


@pytest.mark.parametrize("name, history", [
    ("chain-history-optionsdx", "optionsdx"),
    ("chain-history-github-mirror", "github-mirror"),
    ("chain-history-thetadata", "thetadata"),
    ("options-chain-thetadata", "thetadata"),
])
def test_the_chain_history_sources_read_their_own_slice(name, history):
    db = _Database(estimate=0)
    source = get_source(name)
    source.stored_rows = lambda db: 60_000_000  # the load registry
    stored(db, source)
    assert db.calls == [("bounds", "date", (("source", history),), False)]
    assert source.dated_table.qualified == "options.chain_history_loads"


def test_the_status_line_marks_how_the_rows_were_had():
    span = (date(2010, 1, 4), date(2023, 12, 29))
    assert status_line("a", "s.t", Stored(5, "counted", *span)).endswith("5 rows  2010-01-04 -> 2023-12-29")
    assert "~150000000 rows" in status_line("a", "s.t", Stored(150_000_000, "estimated", *span))
    assert status_line("a", "s.t", Stored(5, "registry", *span)).endswith("(rows from the load registry)")


def test_where_quotes_its_values_as_literals():
    assert _where(()).as_string(None) == ""
    assert _where((("source", "o'dx"),)).as_string(None) == """ WHERE "source" = 'o''dx'"""


def test_a_min_max_plan_scans_unless_an_index_replaced_its_aggregate():
    index = {"Node Type": "Result", "Plans": [{"Node Type": "Limit", "Plans": [{"Node Type": "Index Only Scan"}]}]}
    scan = {"Node Type": "Aggregate", "Plans": [{"Node Type": "Gather", "Plans": [{"Node Type": "Seq Scan"}]}]}
    slice_ = {"Node Type": "Aggregate", "Plans": [{"Node Type": "Bitmap Heap Scan"}]}
    assert not _scans(index)
    assert _scans(scan) and _scans(slice_)
    assert _plan('[{"Plan": {"Plan Rows": 12}}]')["Plan"]["Plan Rows"] == 12
