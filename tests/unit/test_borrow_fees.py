"""borrow-fees: the broker's file read whole or refused, dated by the session
it is known before, and a missing stock told apart from a missing fee."""

from datetime import date, datetime
from decimal import Decimal

import pytest

from data_ingest.core.source import Window
from data_ingest.sources import borrow_fees
from data_ingest.sources.borrow_fees import NEW_YORK, BorrowFees, parse, session_of

HEADER = "#SYM|CUR|NAME|CON|ISIN|REBATERATE|FEERATE|AVAILABLE|FIGI|"
# Made-up companies and figures.
LINES = (
    "AAA|USD|ALPHA INC|101|XXXXXXX00001|3.6300|0.5000|300000|BBG000000001|",
    "BBB B|USD|BETA INC-CL B|102|XXXXXXX00002|-35.1200|39.2500|>10000000||",
    "CCC|USD|GAMMA INC|103|XXXXXXX00003|NA|NA|2000||",
    "DDD|EUR|DELTA AG|104|XXXXXXX00004|1.0000|0.2500|5000||",
)


def text(lines=LINES, stamp="2026.12.24|08:45:02", header=HEADER, count=None):
    return "\r\n".join([f"#BOF|{stamp}", header, *lines, f"#EOF|{len(lines) if count is None else count}"]) + "\r\n"


def at(*moment):
    return datetime(*moment, tzinfo=NEW_YORK)


def source(monkeypatch, content, now, tickers=("AAA", "BBB-B", "CCC")):
    monkeypatch.setattr(borrow_fees, "sp500_members", lambda: list(tickers))
    return BorrowFees(get=lambda url: content, now=lambda: now)


def test_a_file_is_read_by_the_name_of_its_columns():
    written, lines = parse(text())
    assert written == at(2026, 12, 24, 8, 45, 2)
    assert set(lines) == {"AAA", "BBB-B", "CCC"}  # DDD is not in dollars
    assert lines["AAA"].fee_rate == Decimal("0.5000") and lines["AAA"].available == 300000
    assert lines["BBB-B"].rebate_rate == Decimal("-35.1200")
    assert (lines["BBB-B"].available, lines["BBB-B"].available_is_floor) == (10000000, True)
    assert lines["CCC"].fee_rate is None and lines["CCC"].available == 2000
    swapped = text(["AAA|7|0.2500|USD|1.5000|101"], header="#SYM|AVAILABLE|FEERATE|CUR|REBATERATE|CON")
    assert parse(swapped)[1]["AAA"] == (101, Decimal("0.2500"), Decimal("1.5000"), 7, False)


@pytest.mark.parametrize("content, why", [
    (text(count=5), "cut"),
    (text().rsplit("#EOF", 1)[0], "cut"),
    ("<html>moved</html>", "format"),
    (text(header=HEADER.replace("FEERATE", "FEE")), "FEERATE"),
    (text([LINES[0], LINES[0]]), "twice"),
    (text([LINES[0].replace("0.5000", "?")]), "unreadable rate"),
    (text([LINES[0].replace("ALPHA INC", "ALPHA|INC")]), "unreadable line"),
])
def test_a_file_that_is_not_whole_is_refused(content, why):
    with pytest.raises(ValueError, match=why):
        parse(content)


def test_a_file_belongs_to_the_next_session_that_opens():
    assert session_of(at(2026, 12, 24, 9, 29, 59)) == date(2026, 12, 24)
    assert session_of(at(2026, 12, 24, 9, 30)) == date(2026, 12, 28)  # Christmas, then a weekend
    assert session_of(at(2026, 12, 25, 23, 44)) == date(2026, 12, 28)


def test_each_member_has_a_row_and_a_status(monkeypatch):
    src = source(monkeypatch, text(), at(2026, 12, 24, 9, 5), [f"M{i}" for i in range(20)] + ["AAA", "BBB-B", "CCC", "EEE", "FFF"])
    monkeypatch.setattr(borrow_fees, "MIN_FOUND", 0)
    frame = src.rows(seen={"AAA", "EEE"}).set_index("ticker")
    assert list(src.fetch(Window.recent(0)).columns) == src.table.column_names
    assert set(frame["date"]) == {date(2026, 12, 24)} and len(frame) == 25
    assert frame.loc[["AAA", "BBB-B", "CCC", "EEE", "FFF"], "status"].tolist() == [
        "available", "available", "fee_unpublished", "no_supply", "not_covered"]
    # Only a published fee is a number, and an absent stock has no conid.
    assert frame["fee_rate"].notna().sum() == 2 and frame["conid"].notna().sum() == 3


def test_a_stale_file_is_not_written_for_a_later_session(monkeypatch):
    with pytest.raises(RuntimeError, match="for the session of 2026-12-24"):
        source(monkeypatch, text(), at(2026, 12, 28, 9, 5)).fetch(Window.recent(0))


def test_a_file_without_the_members_fails_the_run(monkeypatch):
    with pytest.raises(RuntimeError, match="only 1 of 3 members"):
        source(monkeypatch, text(), at(2026, 12, 24, 9, 5), ["AAA", "XXX", "YYY"]).fetch(Window.recent(0))
