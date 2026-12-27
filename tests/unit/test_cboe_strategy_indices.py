"""cboe-strategy-indices: Cboe's levels as published, on sessions only."""

import logging
from datetime import date
from decimal import Decimal

import pytest

from data_ingest.core.source import Window
from data_ingest.sources.cboe_strategy_indices import CboeStrategyIndices

FILES = {
    # 2026-12-06 is a Sunday.
    # and 1991 is before the daily history.
    "PUT": "DATE,PUT\n03/04/1991,153.500000\n12/03/2026,2700.123456\n12/04/2026,2701.500000\n12/06/2026,2701.500000\n12/07/2026,2000.000000\n",
    "BXM": "DATE,BXM\n12/04/2026,2400.010000\n12/07/2026,2401.000000\n",
}


def source(files=FILES):
    return CboeStrategyIndices(get=lambda url: files[url.rsplit("/", 1)[1].split("_")[0]])


def test_the_whole_history_is_the_published_levels_of_the_sessions(caplog):
    frame = source().fetch(Window.everything())
    assert list(frame.columns) == CboeStrategyIndices.table.column_names
    levels = {(r.index_id, r.date): r.close for r in frame.itertuples()}
    assert levels[("PUT", date(2026, 12, 3))] == Decimal("2700.123456")
    assert ("PUT", date(2026, 12, 6)) not in levels and len(levels) == 5
    # A fall of 26 % in a day is stored, and said.
    assert "PUT goes from 2701.500000" in caplog.text
    assert frame["source"].str.endswith("_History.csv").all()


def test_a_routine_run_keeps_its_window():
    frame = source().fetch(Window(start=date(2026, 12, 5), end=date(2026, 12, 7)))
    assert set(zip(frame["index_id"], frame["date"])) == {("PUT", date(2026, 12, 7)), ("BXM", date(2026, 12, 7))}


def test_a_session_without_a_level_is_said_not_filled(caplog):
    caplog.set_level(logging.WARNING)
    files = {**FILES, "BXM": "DATE,BXM\n12/03/2026,2400\n12/07/2026,2401\n"}
    frame = source(files).fetch(Window.everything())
    assert date(2026, 12, 4) not in set(frame.loc[frame["index_id"] == "BXM", "date"])
    assert "BXM: 1 sessions" in caplog.text


def test_a_file_that_cannot_be_read_fails_the_run():
    with pytest.raises(ValueError, match="PUT"):
        source({**FILES, "PUT": "<html>moved</html>"}).fetch(Window.everything())
