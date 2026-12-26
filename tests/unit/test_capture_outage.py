"""The time a recorded day is without data (#119): what is counted, that the
sidecar and a replay of the file agree, that a restart, a crash, midnight or a
silence still going on do not falsify it, and what raises the alert.

The feed is made up: one message moves the book, a snapshot starts it again.
Every message is received 30 ms after the exchange's time."""

import asyncio
import json
import socket
import threading
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta

import pytest

from data_ingest import cli
from data_ingest.capture import service
from data_ingest.capture.bitstamp import Instrument, Snapshot
from data_ingest.capture.events import RECORD, EventType, Side
from data_ingest.capture.files import events_file, record_chunks
from data_ingest.capture.health import CHECKS, MOST_LOST, SILENT, health
from data_ingest.capture.housekeeping import tidy
from data_ingest.capture.outage import SECOND, Outage, day_start
from data_ingest.capture.service import Recorder
from data_ingest.capture.verify import verify
from data_ingest.capture.writer import DayWriter, settle, unsettled_days
from data_ingest.core.health import health_server
from data_ingest.sources import capture_catalogue
from data_ingest.sources.capture_catalogue import CaptureCatalogue, CaptureSilent, scan

BTCUSD = Instrument("bitstamp", "btcusd", price_decimals=2, qty_decimals=8)
LATENCY = 30_000_000


def utc(text, day=11):
    """A time of October 2026."""
    return datetime.fromisoformat(f"2026-10-{day:02d}T{text}+00:00")


def ns(text, day=11):
    when = utc(text, day)
    return int(when.timestamp()) * SECOND + when.microsecond * 1000


def start(root, now):
    """A recorder, and what the service does beside it when it starts."""
    recorder = Recorder(root, BTCUSD, now=now)
    asyncio.run(service._count_earlier(recorder))
    settle(root, BTCUSD, recorder.writer.day)
    return recorder


class Station:
    """A recorder and the feed it listens to."""

    def __init__(self, root, text, day=11):
        self.root = root
        self.sent = 0
        self.recorder = start(root, ns(text, day))

    def say(self, text, day=11, late=0):
        """A new order that rests, received `late` seconds later than usual."""
        self.message(ns(text, day), late)

    def message(self, at, late=0):
        self.sent += 1
        self.recorder.on_message(
            {"event": "order_created", "event_id": f"e{self.sent}", "pre_event_id": f"e{self.sent - 1}",
             "data": {"id": at // 1000, "order_type": 0, "price_str": "83000.00", "amount_str": "1.0",
                      "amount_traded": "0", "microtimestamp": str(at // 1000)}}, at + LATENCY + late * SECOND)

    def book(self, text, day=11):
        """A message, then the snapshot the book starts from, dated `text`."""
        at = ns(text, day)
        self.message(at - SECOND)
        orders = ((1, Side.BUY, 8340000, 100), (2, Side.SELL, 8341000, 100))
        self.recorder.on_snapshot(Snapshot(at // 1000, orders), at + LATENCY)
        assert self.recorder.live

    def cut(self):
        self.recorder.interrupt("disconnections")
        self.sent = 0

    def stop(self, text, day=11):
        self.recorder.close(ns(text, day))


def path_of(root, day, suffix):
    return root / "bitstamp" / "btcusd" / f"btcusd-2026-10-{day:02d}{suffix}"


def sidecar(root, day=11):
    return json.loads(path_of(root, day, ".json").read_text())


def counted(root, day=11):
    """The count of the sidecar, which a replay of the day's file must give
    too (the days of these tests are over)."""
    found = sidecar(root, day)
    if events_file(path_of(root, day, "")) and found["closed"]:
        assert verify(path_of(root, day, ".qmev"))["outage"] == {
            name: found[name] for name in ("last_ts", "seconds_without_data", "counted_to")}
    return found["seconds_without_data"]


# ── what is counted ──────────────────────────────────────────────────────────


def test_a_day_lacks_its_start_its_holes_and_its_end(tmp_path):
    station = Station(tmp_path, "00:00:08")
    station.book("00:00:10")
    # Twelve hours without a message, and none missed: the book did not move.
    station.say("12:00:00")
    station.cut()
    station.book("12:00:07.250")
    station.say("23:59:58")
    station.say("00:00:01", day=12)  # nothing was lost over midnight
    assert counted(tmp_path) == 10 + 7.25 + 2
    station.stop("00:00:01.500", day=12)
    # The next day starts with the book it inherits, known since midnight.
    assert sidecar(tmp_path, 12)["seconds_without_data"] == 0.5


def test_the_clock_is_the_exchange_s(tmp_path):
    # As on 10 December 2026: a machine short of memory, a recorder five minutes behind at midnight.
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:01")
    station.say("23:54:30")
    station.say("23:55:00", late=360)  # received at 00:01:00
    assert counted(tmp_path) == 1 + 330
    station.stop("00:01:00", day=12)
    # Those last minutes are in the file of the 12th, which lacks what came after midnight.
    assert sidecar(tmp_path, 12)["seconds_without_data"] == 60


@pytest.mark.parametrize("ts, clear, now, seconds", [
    ("00:00:00", True, "00:00:00", 0),
    ("00:00:05", True, "00:00:05", 5),
    ("00:00:05", True, "00:00:07", 7),
    ("00:00:05", False, "00:00:07", 2),
    ("00:00:07", True, "00:00:05", 7),  # the machine's clock is late: never less than what is known
])
def test_the_count_event_by_event(ts, clear, now, seconds):
    outage = Outage(date(2026, 10, 11))
    outage.event(ns(ts), clear)
    assert outage.until(ns(now)) == seconds * SECOND


def test_only_the_time_of_the_day_counts():
    outage = Outage(date(2026, 10, 11))
    outage.event(ns("23:59:50", day=10), True)
    outage.event(ns("23:59:55", day=10), False)
    assert outage.until(ns("00:00:03")) == 3 * SECOND
    outage.event(ns("00:00:04"), True)
    outage.event(ns("23:59:59"), False)
    outage.event(ns("00:00:09", day=12), True)
    assert outage.until(ns("08:00:00", day=12)) == 5 * SECOND
    assert Outage(date(2026, 10, 11)).until(ns("08:00:00", day=12)) == 86_400 * SECOND


def test_blocks_of_records_count_like_single_events(tmp_path):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:01")
    for hour in range(1, 5):
        station.say(f"0{hour}:00:00")
        station.cut()
        station.book(f"0{hour}:00:0{hour + 2}")
    station.stop("05:00:00")
    records = b"".join(record_chunks(station.recorder.writer.path))
    for size in (1, 2, 3, 7, 1000):
        outage = Outage(date(2026, 10, 11))
        step = size * RECORD.size
        outage.replay(records[i:i + step] for i in range(0, len(records), step))
        assert outage.until(outage.last_ts) == (1 + 3 + 4 + 5 + 6) * SECOND
        assert outage.last_ts == station.recorder.writer.outage.last_ts


@pytest.mark.parametrize("size", [1, 2, 3, 4, 100])
def test_a_time_that_goes_back_does_not_count_twice(size):
    # The exchange's times are not in order, nor is a fresh book always dated after the last event.
    events = [("00:00:02", True), ("00:00:09", False), ("00:00:05", False), ("00:00:07", True), ("00:00:08", False),
              ("00:00:20", True), ("00:00:30", False), ("00:00:25", False)]
    one_by_one, in_blocks = Outage(date(2026, 10, 11)), Outage(date(2026, 10, 11))
    for text, clear in events:
        one_by_one.event(ns(text), clear)
    records = [RECORD.pack(ns(text), 0, n, 1, 1, 1, EventType.CLEAR if clear else EventType.ADD, 0)
               for n, (text, clear) in enumerate(events, 1)]
    in_blocks.replay(b"".join(records[n:n + size]) for n in range(0, len(records), size))
    for outage in (one_by_one, in_blocks):
        assert outage.describe(ns("00:00:31")) == {
            "last_ts": ns("00:00:30"), "seconds_without_data": 2 + 11 + 1, "counted_to": ns("00:00:31")}
    late = Outage(date(2026, 10, 11))
    late.event(ns("00:00:03"), True)
    late.event(ns("00:00:01"), True)
    assert late.last_ts == ns("00:00:03")


def test_what_an_earlier_run_recorded_goes_before_what_this_one_did():
    earlier, outage = Outage(date(2026, 10, 11)), Outage(date(2026, 10, 11))
    outage.complete = False
    for text, clear in (("00:00:02", True), ("00:00:09", False)):
        earlier.event(ns(text), clear)
    for text, clear in (("00:00:12", True), ("00:00:20", False)):
        outage.event(ns(text), clear)
    assert outage.describe(ns("00:00:21"))["seconds_without_data"] is None
    outage.follow(earlier)
    assert outage.describe(ns("00:00:21"))["seconds_without_data"] == 2 + 3 + 1


def test_a_day_that_has_not_begun_lacks_nothing():
    assert Outage(date(2026, 10, 11)).describe(ns("23:59:00", day=10)) == {
        "last_ts": None, "seconds_without_data": 0, "counted_to": ns("00:00:00")}


# ── restarts ─────────────────────────────────────────────────────────────────


def test_the_19th_of_december_is_seen(tmp_path):
    # The server was switched off at 07:48:50 and came back at 11:19.
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:00.500")
    station.say("07:48:49.500")
    station.stop("07:48:50")
    assert sidecar(tmp_path)["seconds_without_data"] == 1

    station = Station(tmp_path, "11:19:10")
    station.book("11:19:12")
    station.say("23:59:59.500")
    station.say("00:00:00.500", day=12)
    assert counted(tmp_path) == 0.5 + 3.5 * 3600 + 22.5 + 0.5
    # What was there to see it with until now.
    assert sidecar(tmp_path)["quality"]["gaps"] == 1 and "disconnections" not in sidecar(tmp_path)["quality"]


def test_events_written_after_the_last_sidecar_are_counted_after_a_crash(tmp_path):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:01")
    station.say("10:00:00")
    station.recorder.writer.save(now=ns("10:00:00"))
    saved = path_of(tmp_path, 11, ".json").read_bytes()
    station.cut()
    station.book("10:00:05")
    station.say("10:00:06")
    station.recorder.writer.close()
    path_of(tmp_path, 11, ".json").write_bytes(saved)  # killed before the next save

    station = Station(tmp_path, "10:00:20")
    station.book("10:00:30")
    station.say("23:59:59")
    station.say("00:00:00", day=12)
    assert counted(tmp_path) == 1 + 5 + 24 + 1


@pytest.mark.parametrize("damage", ["cut", "zeros", "header"])
def test_events_a_power_cut_took_back_are_not_counted_as_known(tmp_path, damage):
    # On 11 December 2026 the sidecar outlived most of the events it described.
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:01")
    station.say("02:00:00")
    kept = station.recorder.writer.events
    station.cut()
    station.book("02:00:09")
    station.say("03:00:00")
    station.stop("03:00:00")
    assert sidecar(tmp_path)["seconds_without_data"] == 10
    path = path_of(tmp_path, 11, ".qmev")
    whole = path.read_bytes()
    left = whole[:8 + kept * RECORD.size]
    if damage == "header":  # nothing can read that file any more, but the recording must go on
        path.write_bytes(b"\x00" * 8 + left[8:])
        station = Station(tmp_path, "03:10:00")
        assert station.recorder.writer.outage.until(ns("02:00:00")) == SECOND
        return
    path.write_bytes(left + (b"\x00" * (len(whole) - len(left)) if damage == "zeros" else b""))

    station = Station(tmp_path, "03:10:00")
    station.book("03:10:00")
    # Once more, after a stop.
    station.stop("03:10:00")
    station = Station(tmp_path, "03:10:05")
    station.book("03:10:06")
    station.say("23:59:59")
    station.say("00:00:00", day=12)
    assert counted(tmp_path) == 1 + 70 * 60 + 6 + 1


def test_a_day_begun_by_a_version_without_the_count_is_counted_from_its_file(tmp_path):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:03")
    station.say("09:00:00")
    station.stop("09:00:00")
    old = {k: v for k, v in sidecar(tmp_path).items() if k not in ("last_ts", "seconds_without_data", "counted_to")}
    path_of(tmp_path, 11, ".json").write_text(json.dumps(old))
    station = Station(tmp_path, "09:00:02")
    station.stop("09:00:04")
    assert sidecar(tmp_path)["seconds_without_data"] == 3 + 4


# ── a silence that lasts ─────────────────────────────────────────────────────


def test_a_silence_still_going_on_is_counted_in_each_of_its_days(tmp_path):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:00")
    station.say("23:50:00")
    station.cut()
    station.recorder.tick_idle(ns("23:55:00"))
    assert (sidecar(tmp_path)["seconds_without_data"], sidecar(tmp_path)["closed"]) == (300, False)
    station.recorder.tick_idle(ns("00:00:00", day=12))
    assert (counted(tmp_path), sidecar(tmp_path)["closed"]) == (600, True)
    station.recorder.tick_idle(ns("00:20:00", day=12))
    # Nothing recorded yet on the 12th: a sidecar, no events.
    assert sidecar(tmp_path, 12)["seconds_without_data"] == 1200
    assert (sidecar(tmp_path, 12)["events"], events_file(path_of(tmp_path, 12, ""))) == (0, None)
    row = dict(zip(CaptureCatalogue.table.column_names, scan(tmp_path, utc("00:20:00", day=12))[1]))
    assert (row["path"], row["closed"], row["seconds_without_data"]) == (None, False, 1200)

    station.book("00:30:00", day=12)
    station.say("23:59:59", day=12)
    station.say("00:00:00", day=13)
    assert counted(tmp_path, 12) == 1800 + 1
    assert "gaps" not in sidecar(tmp_path, 12)["quality"]


def test_the_service_goes_on_counting_while_no_connection_can_be_made(tmp_path, monkeypatch):
    station = Station(tmp_path, "10:00:00")
    station.book("10:00:00")
    station.stop("10:00:00")
    clock = [ns("10:00:00")]

    def now():
        clock[0] += SECOND
        return clock[0]

    def refused(*args, **kwargs):
        raise ConnectionError("refused")

    monkeypatch.setattr(service.time, "time_ns", now)
    monkeypatch.setattr(service, "TICK_EVERY", 0.001)
    monkeypatch.setattr(service, "fetch_instrument", lambda pair: BTCUSD)
    monkeypatch.setattr("websockets.asyncio.client.connect", refused)
    seen = []

    async def record():
        task = asyncio.create_task(service.run(tmp_path, ["btcusd"]))
        while clock[0] < ns("10:05:00") and not task.done():
            await asyncio.sleep(0.001)
        seen.append((sidecar(tmp_path), clock[0]))
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(asyncio.wait_for(record(), 20))
    # Ten hours before the first book, then the silence, up to the last save: every 15 s.
    (found, at), = seen
    assert at - 20 * SECOND <= found["counted_to"] <= at
    assert found["seconds_without_data"] == 10 * 3600 + (found["counted_to"] - ns("10:00:00")) / SECOND


def test_a_live_recording_changes_day_with_a_message_not_with_the_clock(tmp_path):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:00")
    station.say("23:59:59")
    station.recorder.tick(ns("00:00:01", day=12))
    station.recorder.tick_idle(ns("00:00:02", day=12))
    assert station.recorder.writer.day == date(2026, 10, 11)
    station.say("00:00:02", day=12)
    station.stop("00:00:02", day=12)
    # The book went over midnight with it.
    assert (counted(tmp_path), sidecar(tmp_path, 12)["seconds_without_data"]) == (1, 0)
    assert sidecar(tmp_path, 12)["events"] == 5


def test_a_tick_that_fails_does_not_stop_the_others(monkeypatch):
    ticks = []

    class Pair:
        instrument = BTCUSD

        def __init__(self, broken):
            self.broken = broken

        def tick_idle(self, now):
            ticks.append(self.broken)
            if self.broken:
                raise OSError("disk full")

    monkeypatch.setattr(service, "TICK_EVERY", 0.001)

    async def count():
        task = asyncio.create_task(service._keep_counting([Pair(True), Pair(False)]))
        while len(ticks) < 4 and not task.done():
            await asyncio.sleep(0.001)
        task.cancel()

    asyncio.run(asyncio.wait_for(count(), 10))
    assert ticks[:4] == [True, False, True, False]


def test_the_days_nobody_recorded_are_settled_when_the_service_is_back(tmp_path):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:00")
    station.say("22:00:00")
    station.stop("22:00:01")
    Station(tmp_path, "06:00:00", day=14).stop("06:00:10", day=14)
    assert [sidecar(tmp_path, day)["seconds_without_data"] for day in (11, 12, 13, 14)] == [
        2 * 3600, 86_400, 86_400, 6 * 3600 + 10]
    assert [sidecar(tmp_path, day)["closed"] for day in (11, 12, 13, 14)] == [True, True, True, False]
    assert counted(tmp_path) == 2 * 3600 and sidecar(tmp_path)["events"] == 4
    assert [path.name for path in tmp_path.rglob("*.qmev")] == ["btcusd-2026-10-11.qmev"]
    # Settled once: the next start has nothing to do, even if the 14th left no trace.
    assert unsettled_days(tmp_path, BTCUSD, date(2026, 10, 14)) == []
    path_of(tmp_path, 14, ".json").unlink()
    assert unsettled_days(tmp_path, BTCUSD, date(2026, 10, 14)) == []


def test_a_new_day_that_cannot_be_opened_is_tried_again(tmp_path, monkeypatch):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:00")
    station.say("23:59:59")
    monkeypatch.setattr(service, "DayWriter", lambda *args: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        station.say("00:00:01", day=12)
    monkeypatch.undo()
    station.cut()  # what the session does of any error
    station.book("00:00:05", day=12)
    station.stop("00:00:05", day=12)
    assert (counted(tmp_path), sidecar(tmp_path)["events"]) == (1, 4)
    assert (sidecar(tmp_path, 12)["seconds_without_data"], sidecar(tmp_path, 12)["events"]) == (5, 3)


def test_a_day_that_ended_without_an_event_is_settled_like_the_others(tmp_path):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:00")
    station.say("23:00:00")
    station.cut()
    station.recorder.tick_idle(ns("00:00:00", day=12))
    station.stop("08:00:00", day=12)  # still silent when the service stops
    assert (sidecar(tmp_path, 12)["seconds_without_data"], sidecar(tmp_path, 12)["closed"]) == (8 * 3600, False)
    Station(tmp_path, "00:00:00", day=13)
    assert (sidecar(tmp_path, 12)["seconds_without_data"], sidecar(tmp_path, 12)["closed"]) == (86_400, True)


def test_a_closed_day_is_counted_to_its_end_whatever_the_clock_says(tmp_path, monkeypatch):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:00")
    monkeypatch.setattr(service.time, "time_ns", lambda: ns("18:00:00"))
    station.recorder.writer.close(closed=True)
    assert (sidecar(tmp_path)["seconds_without_data"], sidecar(tmp_path)["counted_to"]) == (86_400, ns("00:00:00", day=12))


def test_a_day_that_could_not_be_settled_at_the_time_is_later(tmp_path):
    stopped(tmp_path, "10:00:00")
    before = path_of(tmp_path, 11, ".json").read_bytes()
    stopped(tmp_path, "10:00:00", day=13)
    settle(tmp_path, BTCUSD, date(2026, 10, 14))
    assert unsettled_days(tmp_path, BTCUSD, date(2026, 10, 14)) == []
    # As if the disk had been full for the first two days, and not for the third.
    path_of(tmp_path, 11, ".json").write_bytes(before)
    path_of(tmp_path, 12, ".json").unlink()
    assert unsettled_days(tmp_path, BTCUSD, date(2026, 10, 14)) == [date(2026, 10, 11), date(2026, 10, 12)]
    # The day being recorded is the recorder's.
    assert unsettled_days(tmp_path, BTCUSD, date(2026, 10, 11)) == []


def housekeep(root, recorder, monkeypatch, text, day):
    """One round of the service's housekeeping, at that time."""
    done = threading.Event()

    def tidy_once(*args):
        try:
            return tidy(*args)
        finally:
            done.set()

    async def one_round():
        task = asyncio.create_task(service._housekeep(root, [recorder], 0))
        while not done.is_set() and not task.done():
            await asyncio.sleep(0.001)
        task.cancel()

    with monkeypatch.context() as patch:
        patch.setattr(service, "tidy", tidy_once)
        patch.setattr(service.time, "time_ns", lambda: ns(text, day))
        asyncio.run(asyncio.wait_for(one_round(), 20))
    assert done.is_set()


def test_the_housekeeping_leaves_the_day_being_recorded_alone(tmp_path, monkeypatch):
    # Midnight has gone by, but no message has come to say so: the file of the 11th is still being written.
    station = Station(tmp_path, "23:50:00")
    station.book("23:50:00")
    for second in range(300):
        station.say(f"23:{51 + second // 60}:{second % 60:02d}")
    path = path_of(tmp_path, 11, ".qmev")
    # A write that was cut short, which a second writer would take for the end of a crash and drop.
    station.recorder.tick(ns("23:56:00"))
    with open(path, "ab") as events:
        events.write(b"\x01" * 20)
    before, said = path.read_bytes(), sidecar(tmp_path)
    assert unsettled_days(tmp_path, BTCUSD, date(2026, 10, 12)) == [date(2026, 10, 11)]  # but the recorder is still there
    housekeep(tmp_path, station.recorder, monkeypatch, "00:00:03", day=12)
    assert path.read_bytes() == before and sidecar(tmp_path) == said
    with open(path, "r+b") as events:
        events.truncate(len(before) - 20)

    station.say("23:59:59")
    station.say("00:00:04", day=12)
    report = verify(path)
    assert (report["ok"], report["events"]) == (True, 3 + 300 + 1)
    assert counted(tmp_path) == 23 * 3600 + 50 * 60 + 1
    housekeep(tmp_path, station.recorder, monkeypatch, "00:10:03", day=12)
    assert not path.exists() and path_of(tmp_path, 11, ".qmev.xz").exists()


def test_a_day_that_ends_during_a_round_of_housekeeping_is_settled_by_the_next(tmp_path, monkeypatch):
    # A start seconds before midnight: the file of the 11th was not gone over when the day changed.
    stopped(tmp_path, "10:00:00")
    recorder = Recorder(tmp_path, BTCUSD, now=ns("23:59:58"))

    def midnight(*args):
        failed = settle(*args)
        recorder.tick_idle(ns("00:00:03", day=12))
        return failed

    with monkeypatch.context() as patch:
        patch.setattr(service, "settle", midnight)
        housekeep(tmp_path, recorder, monkeypatch, "00:00:03", day=12)
    assert recorder.writer.day == date(2026, 10, 12)
    assert (sidecar(tmp_path)["seconds_without_data"], sidecar(tmp_path)["closed"]) == (None, False)
    assert path_of(tmp_path, 11, ".qmev").exists()
    housekeep(tmp_path, recorder, monkeypatch, "00:10:03", day=12)
    assert (sidecar(tmp_path)["seconds_without_data"], sidecar(tmp_path)["closed"]) == (86_400, True)
    assert path_of(tmp_path, 11, ".qmev.xz").exists()


def test_a_day_that_could_not_be_settled_is_not_compressed_yet(tmp_path, monkeypatch):
    # The disk was full when it was settled, and has room again when it would be compressed (#127).
    stopped(tmp_path, "10:00:00")
    recorder = Recorder(tmp_path, BTCUSD, now=ns("00:00:03", day=12))
    with monkeypatch.context() as patch:
        def full(*args, **kwargs):
            raise OSError(28, "No space left on device")
        patch.setattr(DayWriter, "save", full)
        housekeep(tmp_path, recorder, monkeypatch, "00:00:03", day=12)
    assert path_of(tmp_path, 11, ".qmev").exists() and not sidecar(tmp_path)["closed"]
    housekeep(tmp_path, recorder, monkeypatch, "00:10:03", day=12)
    assert path_of(tmp_path, 11, ".qmev.xz").exists() and sidecar(tmp_path)["closed"]


def test_a_pair_taken_up_again_after_a_month_was_not_silent_meanwhile(tmp_path):
    station = Station(tmp_path, "10:00:00", day=1)
    station.book("10:00:00", day=1)
    station.stop("10:00:00", day=1)
    start(tmp_path, day_start(date(2026, 11, 2))).close(day_start(date(2026, 11, 2)))
    assert len(list(tmp_path.rglob("*.json"))) == 2
    start(tmp_path, day_start(date(2026, 12, 3))).close(day_start(date(2026, 12, 3)))
    assert len(list(tmp_path.rglob("*.json"))) == 2 + 31


def test_the_events_of_a_day_compressed_after_a_crash_are_left_alone(tmp_path):
    station = Station(tmp_path, "10:00:00")
    station.book("10:00:00")
    station.stop("10:00:00")
    path_of(tmp_path, 11, ".qmev").rename(path_of(tmp_path, 11, ".qmev.xz"))
    before = path_of(tmp_path, 11, ".json").read_bytes()
    Station(tmp_path, "00:00:01", day=12)
    assert path_of(tmp_path, 11, ".json").read_bytes() == before
    assert not path_of(tmp_path, 11, ".qmev").exists()


# ── the catalogue ────────────────────────────────────────────────────────────


def in_catalogue(root, now):
    return [row[-1] for row in scan(root, now)]


def test_the_catalogue_counts_the_time_since_a_sidecar_nobody_writes_any_more(tmp_path):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:05")
    station.say("20:00:00")
    station.stop("20:00:01")
    assert CaptureCatalogue.table.column_names[-1] == "seconds_without_data"
    # A sidecar is up to a save old: that alone is no silence.
    assert in_catalogue(tmp_path, utc("20:01:01")) == [6]
    assert in_catalogue(tmp_path, utc("20:01:02")) == [6 + 61]
    assert in_catalogue(tmp_path, utc("23:00:00")) == [5 + 3 * 3600]
    # The day ends at midnight, whenever it is read.
    assert in_catalogue(tmp_path, utc("09:00:00", day=13)) == [5 + 4 * 3600]


def test_a_day_without_a_count_is_unknown_not_whole(tmp_path):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:05")
    station.stop("20:00:01")
    old = {k: v for k, v in sidecar(tmp_path).items() if k not in ("last_ts", "seconds_without_data", "counted_to")}
    path_of(tmp_path, 11, ".json").write_text(json.dumps(old))
    assert in_catalogue(tmp_path, utc("09:00:00", day=13)) == [None]


def test_the_catalogue_run_fails_while_a_pair_is_silent_after_writing(tmp_path, monkeypatch):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:05")
    station.stop("00:00:05")
    monkeypatch.setattr(capture_catalogue, "CAPTURE_DIR", tmp_path)
    monkeypatch.setattr(capture_catalogue, "CAPTURE_PAIRS", ("btcusd",))
    frames = CaptureCatalogue().frames(None, None)
    assert len(next(frames)) == 1
    with pytest.raises(CaptureSilent, match="btcusd: last event 2026-10-11 00:00:05 UTC"):
        next(frames)

    monkeypatch.setattr(capture_catalogue, "feed_health", lambda root, pair, now: (True, ""))
    assert len(list(CaptureCatalogue().frames(None, None))) == 1
    monkeypatch.setattr(capture_catalogue, "feed_health", lambda root, pair, now: (False, "silent"))
    # Nothing was ever recorded on this machine: nothing to say.
    monkeypatch.setattr(capture_catalogue, "CAPTURE_DIR", tmp_path / "nothing-here")
    assert [len(frame) for frame in CaptureCatalogue().frames(None, None)] == [0]


def test_verify_writes_the_count_an_old_sidecar_lacks(tmp_path, capsys):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:05")
    station.say("20:00:00")
    station.say("00:00:00", day=12)
    events = str(path_of(tmp_path, 11, ".qmev"))
    whole = sidecar(tmp_path)
    old = {k: v for k, v in whole.items() if k not in ("last_ts", "seconds_without_data", "counted_to")}
    path_of(tmp_path, 11, ".json").write_text(json.dumps(old))

    assert cli.main(["capture-verify", events]) == 0
    assert "without data: 14405.000 s of the day" in capsys.readouterr().out
    assert sidecar(tmp_path) == old
    assert cli.main(["capture-verify", "--save", events]) == 0
    assert "written to the sidecar" in capsys.readouterr().out
    assert sidecar(tmp_path) == whole
    # A count the recorder made is not touched.
    path_of(tmp_path, 11, ".json").write_text(json.dumps(whole | {"seconds_without_data": 1.0}))
    assert cli.main(["capture-verify", "--save", events]) == 0
    assert sidecar(tmp_path)["seconds_without_data"] == 1.0


def test_verify_does_not_settle_a_day_that_is_not_over(tmp_path, monkeypatch):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:05")
    station.stop("00:00:05")
    old = {k: v for k, v in sidecar(tmp_path).items() if k != "seconds_without_data"}
    path_of(tmp_path, 11, ".json").write_text(json.dumps(old))
    monkeypatch.setattr("data_ingest.capture.verify.time.time_ns", lambda: ns("23:59:59"))
    assert cli.main(["capture-verify", "--save", str(path_of(tmp_path, 11, ".qmev"))]) == 0
    assert "seconds_without_data" not in sidecar(tmp_path)


# ── the alert ────────────────────────────────────────────────────────────────


def ok(root, now, pairs=("btcusd",)):
    return tuple(health(root, pairs, now)[name][0] for name in CHECKS)


def test_the_feed_is_late_after_three_minutes_and_the_day_after_five(tmp_path):
    assert ok(tmp_path, utc("00:04:00")) == (False, True)
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:00")
    station.say("12:00:00")
    station.cut()
    for minutes, state in ((2, (True, True)), (4, (False, True)), (6, (False, False))):
        station.recorder.tick_idle(ns(f"12:0{minutes}:00"))
        assert ok(tmp_path, utc(f"12:0{minutes}:00")) == state
    assert (SILENT, MOST_LOST) == (timedelta(minutes=3), timedelta(minutes=5))
    assert ok(tmp_path, utc("12:03:00"))[0] and not ok(tmp_path, utc("12:03:00.001"))[0]

    # Recording again: the day still says what it lacks, until midnight.
    station.book("12:07:00")
    station.stop("12:07:00")
    assert ok(tmp_path, utc("12:07:10")) == (True, False)
    assert "420 s without data today" in health(tmp_path, ["btcusd"], utc("12:07:10"))["day"][1]


def test_midnight_does_not_make_a_silence_look_over(tmp_path):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:00")
    station.say("23:50:00")
    station.cut()
    station.recorder.tick_idle(ns("23:59:59"))
    assert ok(tmp_path, utc("00:00:01", day=12)) == (False, True)  # the service has not moved to the new day
    station.recorder.tick_idle(ns("00:00:16", day=12))
    assert sidecar(tmp_path, 12)["last_ts"] is None
    assert ok(tmp_path, utc("00:00:16", day=12)) == (False, True)
    station.recorder.tick_idle(ns("00:06:00", day=12))
    assert ok(tmp_path, utc("00:06:00", day=12)) == (False, False)


def test_a_short_silence_over_midnight_is_no_alert(tmp_path):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:00")
    station.say("23:59:00")
    station.cut()
    station.recorder.tick_idle(ns("00:00:16", day=12))
    # The 12th has no event yet: the last one is the 11th's.
    assert "last event 2026-10-11 23:59:00" in health(tmp_path, ["btcusd"], utc("00:00:16", day=12))["feed"][1]
    assert ok(tmp_path, utc("00:00:16", day=12)) == (True, True)
    station.book("00:00:20", day=12)
    station.stop("00:00:20", day=12)
    assert "last event 2026-10-12 00:00:20" in health(tmp_path, ["btcusd"], utc("00:00:21", day=12))["feed"][1]
    assert ok(tmp_path, utc("00:00:21", day=12)) == (True, True)


def test_a_service_that_stopped_is_late_too(tmp_path):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:00")
    station.stop("12:00:00")
    assert ok(tmp_path, utc("12:10:00")) == (False, False)
    # No sidecar for today: nobody recorded since midnight.
    assert ok(tmp_path, utc("00:05:00", day=12)) == (False, True)
    assert ok(tmp_path, utc("00:05:01", day=12)) == (False, False)


def test_every_pair_must_be_recorded(tmp_path):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:00")
    station.stop("00:00:00")
    assert ok(tmp_path, utc("00:01:00")) == (True, True)
    assert ok(tmp_path, utc("00:01:00"), ("btcusd", "nearusd")) == (False, True)


def test_a_sidecar_of_the_version_before_is_read(tmp_path):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:00")
    station.stop("00:00:00")
    old = {k: v for k, v in sidecar(tmp_path).items() if k not in ("last_ts", "seconds_without_data", "counted_to")}
    path_of(tmp_path, 11, ".json").write_text(json.dumps(old))
    assert ok(tmp_path, utc("00:02:00")) == (True, True)
    assert ok(tmp_path, utc("00:10:00")) == (False, True)
    assert "unknown" in health(tmp_path, ["btcusd"], utc("00:02:00"))["day"][1]


def test_the_page_answers_503_while_the_feed_is_late():
    state = {"feed": (False, "btcusd: last event long ago"), "day": (True, "btcusd: 0 s without data today")}
    server = health_server(CHECKS, lambda now: dict(state) or 1 / 0, 0, "127.0.0.1")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def status(path):
        try:
            return urllib.request.urlopen(f"{base}{path}", timeout=5).status
        except urllib.error.HTTPError as error:
            return error.code

    try:
        assert [status(p) for p in ("/health/feed", "/health/day", "/health", "/health/other", "/")] == [
            503, 200, 503, 404, 404]
        state["feed"] = (True, "")
        assert [status(p) for p in ("/health/feed", "/health")] == [200, 200]
        state.clear()  # a check that raises is a failed one
        assert [status(p) for p in ("/health/feed", "/health/day", "/health")] == [503, 503, 503]
    finally:
        server.shutdown()


def test_a_sidecar_without_a_count_yet_still_says_that_events_arrive(tmp_path):
    # The service has just started again, and has not gone over the file.
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:00")
    station.stop("00:00:00")
    Recorder(tmp_path, BTCUSD, now=ns("00:00:09")).close(ns("00:00:10"))
    assert (sidecar(tmp_path)["last_ts"], sidecar(tmp_path)["seconds_without_data"]) == (None, None)
    assert "last event 2026-10-11 00:00:00" in health(tmp_path, ["btcusd"], utc("00:00:11"))["feed"][1]
    assert ok(tmp_path, utc("00:00:11")) == (True, True)
    assert ok(tmp_path, utc("00:04:00")) == (False, True)
    assert in_catalogue(tmp_path, utc("00:04:00")) == [None]


# ── nothing that measures stops the recording or delays it ───────────────────


class Feed:
    """The exchange and the time, for a whole service: 10 ms go by each time
    the time is asked, and an order arrives each time the service listens."""

    def __init__(self, root, monkeypatch, text, day=11):
        self.root = root
        self.now = ns(text, day)
        self.sent = 0
        monkeypatch.setattr(service.time, "time_ns", self.time_ns)
        monkeypatch.setattr(service, "TICK_EVERY", 0.001)
        monkeypatch.setattr(service, "fetch_instrument", lambda pair: BTCUSD)
        monkeypatch.setattr(service, "fetch_snapshot", self.snapshot)
        monkeypatch.setattr("websockets.asyncio.client.connect", lambda *args, **kwargs: self)

    def time_ns(self):
        self.now += 10_000_000
        return self.now

    def snapshot(self, instrument):
        at = self.time_ns()
        return Snapshot(at // 1000, ((1, Side.BUY, 8340000, 100), (2, Side.SELL, 8341000, 100))), at

    async def __aenter__(self):
        return self

    async def __aexit__(self, *error):
        pass

    async def send(self, message):
        pass

    async def recv(self):
        await asyncio.sleep(0)
        self.sent += 1
        return json.dumps({
            "event": "order_created", "event_id": f"e{self.sent}", "pre_event_id": f"e{self.sent - 1}",
            "data": {"id": 100 + self.sent, "order_type": 0, "price_str": "83000.00", "amount_str": "1.0",
                     "amount_traded": "0", "microtimestamp": str(self.now // 1000)}})

    def record(self, until, **options):
        """Runs the service until `until(sidecar of the 11th)`, and gives that
        sidecar as it is then, and as it is once the service has stopped."""
        found = []

        async def go():
            task = asyncio.create_task(service.run(self.root, ["btcusd"], **options))
            while not task.done() and not (path_of(self.root, 11, ".json").exists() and until(sidecar(self.root))):
                await asyncio.sleep(0.001)
            assert not task.done(), task.exception()
            found.append(sidecar(self.root))
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        asyncio.run(asyncio.wait_for(go(), 20))
        return found[0], sidecar(self.root)


def refuse(monkeypatch, name, error):
    """Makes every opening of a file named so fail."""
    opened = open

    def fail(path, *args, **kwargs):
        if str(path).endswith(name):
            raise error
        return opened(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", fail)


def stopped(root, text, day=11):
    """A recording that stopped in the middle of a day, which nobody closed."""
    station = Station(root, text, day=day)
    station.book(text, day=day)
    station.stop(text, day=day)


def a_port_in_use(monkeypatch):
    taken = socket.create_server(("0.0.0.0", 0))
    monkeypatch.setattr(service, "the_socket", taken, raising=False)  # kept open until the end of the test
    return {"port": taken.getsockname()[1]}


@pytest.mark.parametrize("failure", [
    lambda patch: refuse(patch, "-10.qmev", PermissionError(13, "Permission denied")),
    lambda patch: patch.setattr(service, "settle", lambda *args: 1 / 0),
    lambda patch: patch.setattr(DayWriter, "read_earlier", lambda self: 1 / 0),
    lambda patch: patch.setattr(service.Recorder, "tick_idle", lambda self, now: 1 / 0),
    a_port_in_use,
], ids=["yesterday cannot be read", "settling fails", "today cannot be gone over", "an idle tick fails", "port in use"])
def test_a_measure_that_fails_does_not_stop_the_recording(tmp_path, monkeypatch, failure):
    stopped(tmp_path, "10:00:00")
    stopped(tmp_path, "22:00:00", day=10)
    options = failure(monkeypatch) or {}
    found, _ = Feed(tmp_path, monkeypatch, "11:00:00").record(lambda day: day["events"] > 300, **options)
    assert found["quality"] == {**found["quality"], "gaps": 1, "syncs": 2}
    assert not {"disconnections", "chain_breaks"} & set(found["quality"])


def test_a_full_disk_when_the_last_day_was_not_closed_does_not_stop_the_service(tmp_path, monkeypatch):
    stopped(tmp_path, "22:00:00", day=8)
    write = service.Path.write_text

    def full(path, text, *args, **kwargs):
        if "-11" not in path.name:
            raise OSError(28, "No space left on device")
        return write(path, text, *args, **kwargs)

    monkeypatch.setattr(service.Path, "write_text", full)
    Feed(tmp_path, monkeypatch, "11:00:00").record(lambda day: day["events"] > 300)
    assert not sidecar(tmp_path, 8)["closed"] and not path_of(tmp_path, 9, ".json").exists()
    # Once there is room again, the days are settled as if nothing had happened.
    monkeypatch.undo()
    Station(tmp_path, "12:00:00").stop("12:00:00")
    assert in_catalogue(tmp_path, utc("12:00:00"))[:3] == [86_400] * 3
    assert sidecar(tmp_path, 9)["closed"] and sidecar(tmp_path, 10)["closed"]


def test_a_day_that_cannot_be_settled_does_not_keep_the_next_ones_from_it(tmp_path, monkeypatch):
    stopped(tmp_path, "10:00:00")
    refuse(monkeypatch, "-11.qmev", PermissionError(13, "Permission denied"))
    settle(tmp_path, BTCUSD, date(2026, 10, 14))
    assert not sidecar(tmp_path)["closed"]
    assert [sidecar(tmp_path, day)["seconds_without_data"] for day in (12, 13)] == [86_400, 86_400]


def test_a_read_error_in_the_file_of_the_day_leaves_its_count_unknown(tmp_path, monkeypatch, capsys):
    stopped(tmp_path, "10:00:00")
    read = DayWriter.read_earlier

    def bad_block(writer):
        monkeypatch.setattr(Outage, "replay", lambda self, chunks: (_ for _ in ()).throw(OSError(5, "I/O error")))
        return read(writer)

    monkeypatch.setattr(DayWriter, "read_earlier", bad_block)
    found, last = Feed(tmp_path, monkeypatch, "11:00:00").record(lambda day: day["events"] > 300)
    assert found["seconds_without_data"] is None and last["seconds_without_data"] is None
    assert found["last_ts"] > ns("11:00:00")
    monkeypatch.undo()
    assert in_catalogue(tmp_path, utc("12:00:00")) == [None]
    # Nor does the verification take that for a count.
    assert cli.main(["capture-verify", "--save", str(path_of(tmp_path, 11, ".qmev"))]) == 0
    assert "written to the sidecar" in capsys.readouterr().out
    assert sidecar(tmp_path)["seconds_without_data"] > 13 * 3600


def test_the_recording_does_not_wait_for_what_measures(tmp_path, monkeypatch):
    stopped(tmp_path, "10:00:00")
    stopped(tmp_path, "22:00:00", day=10)
    go_on = threading.Event()

    def slow(function):
        def wait(*args):
            assert go_on.wait(20)
            return function(*args)
        return wait

    monkeypatch.setattr(DayWriter, "read_earlier", slow(DayWriter.read_earlier))
    monkeypatch.setattr(service, "settle", slow(service.settle))
    monkeypatch.setattr(service, "health_server", slow(lambda *args: 1 / 0))
    recorded = []

    def until(day):
        if day["events"] > 300 and not go_on.is_set():
            recorded.append(day)
            go_on.set()
        return bool(recorded) and day["seconds_without_data"] is not None and sidecar(tmp_path, 10)["closed"]

    before = sidecar(tmp_path)["events"]
    _, last = Feed(tmp_path, monkeypatch, "11:00:00").record(until, port=1)
    # Recorded meanwhile, the count being unknown until the file was gone over.
    assert recorded[0]["events"] > before and recorded[0]["seconds_without_data"] is None
    whole = Outage(date(2026, 10, 11))
    whole.replay(record_chunks(path_of(tmp_path, 11, ".qmev")))
    assert whole.describe(last["counted_to"]) == {
        name: last[name] for name in ("last_ts", "seconds_without_data", "counted_to")}


def test_a_day_that_ends_before_its_file_was_gone_over_gets_its_count(tmp_path):
    stopped(tmp_path, "00:00:02")
    station = Station(tmp_path, "23:59:50")
    station.recorder = Recorder(tmp_path, BTCUSD, now=ns("23:59:50"))
    station.book("23:59:55")
    station.say("00:00:00", day=12)
    assert (sidecar(tmp_path)["closed"], sidecar(tmp_path)["seconds_without_data"]) == (False, None)
    station.say("00:00:00", day=13)
    settle(tmp_path, BTCUSD, station.recorder.writer.day)  # the next housekeeping
    assert counted(tmp_path) == 2 + (86_395 - 2) + 5 and sidecar(tmp_path)["closed"]


def test_a_new_day_that_cannot_be_opened_does_not_cut_an_idle_connection(tmp_path, monkeypatch):
    station = Station(tmp_path, "00:00:00")
    station.book("00:00:00")
    station.cut()
    monkeypatch.setattr(service, "DayWriter", lambda *args: 1 / 0)
    station.recorder.tick(ns("00:00:30", day=12))
    with pytest.raises(ZeroDivisionError):  # which `_keep_counting` survives
        station.recorder.tick_idle(ns("00:00:31", day=12))


def test_a_restart_keeps_what_a_day_without_events_already_says(tmp_path):
    station = Station(tmp_path, "00:00:00")
    station.cut()
    station.cut()
    station.recorder.writer.quality["snapshot_errors"] += 7
    station.stop("06:00:00")
    assert sidecar(tmp_path)["events"] == 0
    Station(tmp_path, "06:00:10").stop("06:00:20")
    assert sidecar(tmp_path)["quality"] == {"disconnections": 2, "snapshot_errors": 7}
    Station(tmp_path, "00:00:10", day=12)
    assert (sidecar(tmp_path)["quality"], sidecar(tmp_path)["closed"]) == ({"disconnections": 2, "snapshot_errors": 7}, True)


def test_a_sidecar_that_is_not_one_does_not_stop_the_recording(tmp_path):
    path = path_of(tmp_path, 11, ".json")
    path.parent.mkdir(parents=True)
    for text in ("[]", "null", "\x00" * 40, ""):
        path.write_text(text)
        station = Station(tmp_path, "00:00:00")
        station.book("00:00:00")
        station.stop("00:00:00")
        assert sidecar(tmp_path)["pair"] == "btcusd"


# ── the page of the service ──────────────────────────────────────────────────


def test_the_service_serves_the_page_of_its_pairs(tmp_path, monkeypatch):
    seen, served = {}, threading.Event()

    class Page:
        def __init__(self, names, check, port):
            seen.update(names=names, state=check(utc("12:00:00")), port=port)

        def serve_forever(self):
            served.set()

    monkeypatch.setattr(service, "health_server", Page)
    feed = Feed(tmp_path, monkeypatch, "11:00:00")
    feed.record(lambda day: served.is_set(), port=8080)
    assert (seen["names"], seen["port"]) == (CHECKS, 8080)
    assert seen["state"]["feed"] == (False, "btcusd: no event recorded")
    seen.clear()
    before = sidecar(tmp_path)["events"]
    feed.record(lambda day: day["events"] > before + 100)
    assert seen == {}
