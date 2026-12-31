"""The paper market maker on files written as the capture writes them, against a real
Postgres. Needs the library of Dockerfile.paper-maker (CI installs it at that commit)."""

import dataclasses
import json
import lzma
import threading
from datetime import date, datetime, timedelta, timezone

import numpy as np
import psycopg
import pytest

from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.paper_maker import service, tables
from data_ingest.paper_maker.day import DAY, MINUTE, RECORDS, SECOND, DayReader, midnight

qm = pytest.importorskip("quantmicrostructure")
pytestmark = pytest.mark.postgres

DAY1, DAY2 = date(2026, 12, 14), date(2026, 12, 15)
HEADER = b"QMEV\x01\x00\x00\x00"
VALUES = {"sigma_60s": 0.3, "k": 4.0, "A": 0.2}


@pytest.fixture
def db(monkeypatch):
    try:
        with psycopg.connect(dsn(), connect_timeout=3):
            pass
    except Exception as exc:
        pytest.skip(f"No Postgres reachable at {dsn()}: {exc}")
    schema = "test_paper_maker"
    for name in ("CONFIG", "PARAMETERS", "MINUTES", "FILLS"):
        monkeypatch.setattr(tables, name, dataclasses.replace(getattr(tables, name), schema=schema))
    monkeypatch.setattr(service, "CALIBRATION", dataclasses.replace(service.CALIBRATION, schema=schema))
    monkeypatch.setattr(tables, "ALL", (tables.CONFIG, tables.PARAMETERS, tables.MINUTES, tables.FILLS))
    database = Database(dsn())

    def drop():
        with database.connect() as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')

    drop()
    yield database
    drop()


class Store(service.Store):
    """The calibrations of the test instead of the table of another source."""

    def __init__(self, db, calibrated):
        super().__init__(db)
        self.calibrated = calibrated

    def calibration(self, pair, day):
        usable = [d for d in self.calibrated if day - timedelta(days=service.OLDEST_CALIBRATION) <= d < day]
        return (max(usable), self.calibrated[max(usable)]) if usable else (None, {})


def recording(day, seed, minutes=30):
    """Half an hour of a simulated market from 12:00, as the records of a day file."""
    stream = qm.simulate_zero_intelligence(limit_rate=2.0, market_rate=1.5, cancel_rate=0.2, window=10,
                                           duration=60.0 * minutes, seed=seed)
    arrays = stream.to_arrays()
    out = np.zeros(len(arrays["ts"]), RECORDS)
    for name in ("price", "type", "side", "order_id"):
        out[name] = arrays[name]
    out["ts"] = out["ts_recv"] = arrays["ts"] + midnight(day) + 720 * MINUTE
    out["seq"] = np.arange(1, len(out) + 1)
    out["qty"] = arrays["qty"] * 10**6  # 0.01 coin
    return out


def put(root, day, records, packed=False):
    folder = root / "bitstamp" / "btcusd"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"btcusd-{day}.json").write_text(json.dumps(
        {"day": str(day), "price_decimals": 2, "qty_decimals": 8,
         "last_ts": int(records["ts"][-1]) if len(records) else None}))
    path = folder / f"btcusd-{day}.qmev"
    data = HEADER + records.tobytes()
    if packed:
        path.with_name(path.name + ".xz").write_bytes(lzma.compress(data, preset=0))
    else:
        path.write_bytes(data)
    return path


def rows(db, table, day):
    with db.connect() as conn:
        return conn.execute(f"SELECT * FROM {table.qualified} WHERE date = %s ORDER BY {table.primary_key[-1]}",
                            (day,)).fetchall()


def make(root, store):
    maker = service.PaperMaker(root, "btcusd", store)
    maker.prepare()
    return maker


def offline(root, store, day):
    maker = make(root, store)
    maker.open(day)
    assert maker.step(over=True)
    maker.close()
    return maker


def test_a_day_followed_live_is_the_day_replayed(db, tmp_path):
    records = recording(DAY1, 5)
    data = HEADER + records.tobytes()
    path = put(tmp_path, DAY1, records[:0])
    store = Store(db, {DAY1 - timedelta(days=1): VALUES})
    maker = make(tmp_path, store)
    maker.open(DAY1)
    # The file grows by odd amounts, and half a record is on the disk most times.
    for end in [*range(8, len(data), 70_001), len(data)]:
        path.write_bytes(data[:end]) if end < len(data) // 2 else open(path, "r+b").write(data[:end])
        assert not maker.step(over=False)
    # The recorder compresses the day before the last read.
    put(tmp_path, DAY1, records, packed=True)
    path.unlink()
    assert maker.step(over=True)
    maker.close()
    live = {table: rows(db, table, DAY1) for table in (tables.MINUTES, tables.FILLS, tables.PARAMETERS)}

    assert len(live[tables.MINUTES]) == 1440
    assert len(live[tables.FILLS]) > 50
    assert store.finished("btcusd", maker.config) == {DAY1}
    offline(tmp_path, store, DAY1)
    for table, before in live.items():
        assert rows(db, table, DAY1) == before

    # The account of the last minute is that of the fills.
    names = tables.MINUTES.column_names
    last = dict(zip(names, live[tables.MINUTES][-1]))
    fills = [dict(zip(tables.FILLS.column_names, row)) for row in live[tables.FILLS]]
    signed = [(1 if f["side"] == "buy" else -1) * f["quantity"] for f in fills]
    assert last["fills"] == len(fills)
    assert last["position"] == pytest.approx(sum(signed))
    assert last["pnl"] == pytest.approx(last["spread"] + last["inventory"] - last["fees"])
    assert last["fees"] == pytest.approx(maker.settings.maker_fee * sum(f["price"] * f["quantity"] for f in fills))
    assert last["spread"] == pytest.approx(
        sum(q * (f["mid_before"] - f["price"]) for q, f in zip(signed, fills)))
    assert all(f["maker"] for f in fills)
    assert all(f["markout_60s"] is not None for f in fills if f["ts"] < fills[-1]["ts"] - timedelta(minutes=2))


def test_a_newer_calibration_is_used_from_the_next_minute_and_after_a_restart(db, tmp_path):
    records = recording(DAY1, 6)
    path = put(tmp_path, DAY1, records[:len(records) // 2])
    calibrated = {DAY1 - timedelta(days=2): VALUES}
    store = Store(db, calibrated)
    maker = make(tmp_path, store)
    maker.open(DAY1)
    maker.step(over=False)
    calibrated[DAY1 - timedelta(days=1)] = VALUES | {"k": 1.0}
    maker._asked = -1e9
    maker.step(over=False)
    # Stopped here, with rows of the first half written.
    maker.close()
    put(tmp_path, DAY1, records)
    assert path.exists()
    offline(tmp_path, store, DAY1)
    found = [dict(zip(tables.PARAMETERS.column_names, row)) for row in rows(db, tables.PARAMETERS, DAY1)]
    assert [(p["k"], p["calibration_date"].day) for p in found] == [(4.0, 12), (1.0, 13)]
    half = datetime.fromtimestamp(int(records["ts"][len(records) // 2 - 1]) // SECOND, tz=timezone.utc)
    assert half < found[1]["since"] <= half + timedelta(minutes=2)
    fills = rows(db, tables.FILLS, DAY1)
    assert len(fills) > 20
    # The numbers follow one another: nothing is left of the first run.
    assert [row[4] for row in fills] == list(range(len(fills)))
    # Quotes farther from the mid (1/k) from then on.
    minutes = [dict(zip(tables.MINUTES.column_names, row)) for row in rows(db, tables.MINUTES, DAY1)]

    def width(rows_):
        return np.mean([m["ask"] - m["bid"] for m in rows_ if m["bid"] and m["ask"]])

    quoted = [m for m in minutes if m["mid"]]
    assert width([m for m in quoted if m["ts"] >= found[1]["since"]]) > width(
        [m for m in quoted if m["ts"] < found[1]["since"]])


def test_the_calibration_is_the_latest_of_the_two_days_before(db):
    store = service.Store(db)
    assert store.calibration("btcusd", DAY2) == (None, {})  # the table does not exist yet
    db.ensure_table(service.CALIBRATION)

    def add(day, hour, value):
        store.write(service.CALIBRATION, [("bitstamp", "btcusd", day, hour, "k", value, None, None, "abc")])

    add(DAY2 - timedelta(days=3), -1, 1.0)
    add(DAY2, -1, 2.0)
    assert store.calibration("btcusd", DAY2) == (None, {})  # too old, or the day itself
    add(DAY2 - timedelta(days=2), -1, 3.0)
    assert store.calibration("btcusd", DAY2) == (DAY2 - timedelta(days=2), {"k": 3.0})
    add(DAY1, -1, 4.0)
    add(DAY1, 5, 9.0)  # an hour of the day before, not the day
    assert store.calibration("btcusd", DAY2) == (DAY1, {"k": 4.0})


@pytest.mark.parametrize("calibrated, reason", [
    ({}, "no calibration"),
    ({DAY1 - timedelta(days=3): VALUES}, "no calibration"),
    ({DAY1 - timedelta(days=1): VALUES | {"k": None}}, "no usable k"),
])
def test_without_parameters_nothing_is_quoted_and_the_reason_is_written(db, tmp_path, calibrated, reason):
    put(tmp_path, DAY1, recording(DAY1, 7, minutes=3))
    offline(tmp_path, Store(db, calibrated), DAY1)
    (found,) = [dict(zip(tables.PARAMETERS.column_names, row)) for row in rows(db, tables.PARAMETERS, DAY1)]
    assert found["quoting"] is False and reason in found["reason"]
    assert rows(db, tables.FILLS, DAY1) == []
    assert len(rows(db, tables.MINUTES, DAY1)) == 1440


def test_the_service_catches_up_changes_day_and_leaves_an_unreadable_day(db, tmp_path, monkeypatch):
    monkeypatch.setattr(service, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(service, "MOST_TRIES", 1)
    broken = put(tmp_path, DAY1 - timedelta(days=1), recording(DAY1, 1, minutes=1), packed=True)
    broken.with_name(broken.name + ".xz").write_bytes(b"not xz")
    put(tmp_path, DAY1, recording(DAY1, 8, minutes=5), packed=True)
    records = recording(DAY2, 9, minutes=5)
    put(tmp_path, DAY2, records)
    files = {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*") if p.is_file()}
    maker = service.PaperMaker(tmp_path, "btcusd", Store(db, {DAY1 - timedelta(days=1): VALUES, DAY1: VALUES}))
    stop = threading.Event()
    thread = threading.Thread(target=maker.follow, args=(stop,))
    thread.start()
    try:
        expected = service.moment(int(records["ts"][-1]) // MINUTE * MINUTE)
        for _ in range(1000):
            if maker.written == expected:
                break
            stop.wait(0.02)
        assert maker.written == expected
    finally:
        stop.set()
        thread.join(10)
    assert len(rows(db, tables.MINUTES, DAY1)) == 1440
    assert 0 < len(rows(db, tables.MINUTES, DAY2)) < 1440
    assert rows(db, tables.MINUTES, DAY1 - timedelta(days=1)) == []
    assert {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*") if p.is_file()} == files

    # Late only while the feed is alive: a silent feed is the capture's alert.
    ok, _ = maker.health(expected + timedelta(minutes=1))["rows"]
    assert ok
    ok, said = maker.health(expected + timedelta(minutes=5))["rows"]
    assert ok and "last event" in said
    put(tmp_path, DAY2, np.array([(int(records["ts"][-1]) + 5 * MINUTE, *[0] * 7)], RECORDS))
    ok, _ = maker.health(expected + timedelta(minutes=5))["rows"]
    assert not ok


def test_the_reader_stops_before_what_is_not_a_whole_record(tmp_path):
    records = recording(DAY1, 3, minutes=1)
    path = put(tmp_path, DAY1, records)
    whole = path.read_bytes()
    path.write_bytes(whole + bytes(120))  # zeros of a power cut
    reader = DayReader(path.with_name(path.name[:-5]))
    assert b"".join(reader.new_records()) == whole[8:]
    assert list(reader.new_records()) == []
    path.write_bytes(whole[:200])
    with pytest.raises(ValueError, match="shorter"):
        list(reader.new_records())
    reader.close()
    assert midnight(DAY2) - midnight(DAY1) == DAY
