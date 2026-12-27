"""The order book capture: the event format, the reading of Bitstamp's
messages, the recorder, the verification of a day file, what keeps the files
from filling the disk and the bars computed from them.

The message sequences are the ones Bitstamp sent on BTC/USD on 11 October 2026
(ids shortened, fields trimmed to the ones read). The `network` test at the
bottom records the live feed for half a minute."""

import asyncio
import json
import lzma
import os
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from data_ingest.capture.bars import COLUMNS, minute_bars
from data_ingest.capture.costs import COLUMNS as COST_COLUMNS, day_costs
from data_ingest.capture.bitstamp import Instrument, Normaliser, Snapshot, to_int
from data_ingest.capture.book import Book
from data_ingest.capture.events import Event, EventType, Side, read_events, write_header
from data_ingest.capture.files import events_file, stem_of
from data_ingest.capture.housekeeping import tidy
from data_ingest.capture.service import SECOND, Recorder, run
from data_ingest.capture.verify import verify
from data_ingest.capture.writer import DayWriter, settle, unsettled_days
from data_ingest.sources.capture_catalogue import CaptureCatalogue, scan
from data_ingest.sources.microstructure_bars import MicrostructureBars
from data_ingest.sources.microstructure_costs import MicrostructureCosts

BTCUSD = Instrument("bitstamp", "btcusd", price_decimals=2, qty_decimals=8)
#: 2026-10-11 21:35:45 UTC, in microseconds.
T0 = 1_791_754_545_000_000
BUY, SELL = 0, 1


class Feed:
    """Builds `live_orders` messages, each naming the previous one."""

    def __init__(self):
        self.count = 0

    def message(self, event, order_id, side, price, amount, traded="0", at=T0):
        self.count += 1
        return {
            "event": f"order_{event}",
            "channel": "live_orders_btcusd",
            "event_id": f"e{self.count}",
            "pre_event_id": f"e{self.count - 1}",
            "data": {"id": order_id, "order_type": side, "price_str": price, "amount_str": amount,
                     "amount_traded": traded, "microtimestamp": str(at)},
        }


def snapshot(at=T0, bids=(("83400.00", "1.00000000", "11"),), asks=(("83410.00", "0.50000000", "12"),)):
    body = {"microtimestamp": str(at), "bids": [list(b) for b in bids], "asks": [list(a) for a in asks]}
    return Snapshot.parse(body, BTCUSD)


def loaded():
    normaliser = Normaliser(BTCUSD)
    normaliser.load(snapshot(), ts_recv=0)
    return normaliser


def shapes(events):
    return [(e.type.name, e.side.name, e.order_id, e.price, e.qty) for e in events]


def events_of(path):
    with open(path, "rb") as stream:
        return list(read_events(stream))


# ── the event format ─────────────────────────────────────────────────────────


def test_a_record_is_the_fifty_bytes_quant_microstructure_reads(tmp_path):
    event = Event(ts=1, ts_recv=2, seq=3, order_id=4, price=5, qty=6, type=EventType.TRADE, side=Side.SELL)
    packed = event.pack()
    assert len(packed) == 50
    # Six little-endian 64-bit fields, then the type and the side.
    assert packed == b"".join(n.to_bytes(8, "little") for n in (1, 2, 3, 4, 5, 6)) + bytes([2, 1])

    path = tmp_path / "day.qmev"
    with open(path, "wb") as out:
        write_header(out)
        out.write(packed)
    assert path.read_bytes()[:8] == b"QMEV\x01\x00\x00\x00"
    assert events_of(path) == [event]


def test_reading_refuses_what_is_not_a_whole_event_file(tmp_path):
    path = tmp_path / "day.qmev"
    path.write_bytes(b"NOPE\x01\x00\x00\x00")
    with pytest.raises(ValueError, match="not an event file"):
        events_of(path)
    path.write_bytes(b"QMEV\x02\x00\x00\x00")
    with pytest.raises(ValueError, match="version"):
        events_of(path)
    path.write_bytes(b"QMEV\x01\x00\x00\x00" + b"\x00" * 49)
    with pytest.raises(ValueError, match="truncated"):
        events_of(path)


# ── prices and sizes ─────────────────────────────────────────────────────────


def test_prices_and_sizes_become_integers_without_a_float():
    assert to_int("83407.09", 2) == 8340709
    assert to_int("83407", 2) == 8340700
    assert to_int("0.00006053", 8) == 6053
    assert to_int("0", 8) == 0
    assert to_int("83407.0900", 2) == 8340709
    with pytest.raises(ValueError):
        to_int("83407.095", 2)


def test_the_instrument_comes_from_the_markets_list():
    markets = [{"market_symbol": "ethusd", "counter_decimals": 1, "base_decimals": 8},
               {"market_symbol": "btcusd", "counter_decimals": 2, "base_decimals": 8}]
    instrument = Instrument.from_markets(markets, "btcusd")
    assert instrument == BTCUSD
    assert (instrument.tick_size, instrument.lot_size) == ("0.01", "0.00000001")
    with pytest.raises(KeyError):
        Instrument.from_markets(markets, "nopair")


# ── Bitstamp's messages ──────────────────────────────────────────────────────


def test_a_snapshot_loads_as_a_clear_then_every_order():
    normaliser = Normaliser(BTCUSD)
    events = normaliser.load(snapshot(at=T0 + 123), ts_recv=7)
    assert shapes(events) == [("CLEAR", "BUY", 0, 0, 0), ("ADD", "BUY", 11, 8340000, 100000000),
                              ("ADD", "SELL", 12, 8341000, 50000000)]
    assert all(e.ts == (T0 + 123) * 1000 and e.ts_recv == 7 for e in events)


def test_an_order_that_does_not_cross_rests_and_its_cancellation_removes_it():
    normaliser, feed = loaded(), Feed()
    created = normaliser.apply(feed.message("created", 20, BUY, "83405.00", "0.30000000", at=T0 + 2000), 1)
    assert shapes(created) == [("ADD", "BUY", 20, 8340500, 30000000)]
    assert created[0].ts == (T0 + 2000) * 1000
    cancelled = normaliser.apply(feed.message("deleted", 20, BUY, "83405.00", "0.30000000", at=T0 + 3000), 2)
    assert shapes(cancelled) == [("CANCEL", "BUY", 20, 8340500, 30000000)]
    assert 20 not in normaliser.book.orders and not normaliser.defects


def test_an_order_that_trades_on_arrival_gives_one_trade_and_never_rests():
    # A buy at 83438.00 takes 0.00006053 from the sell resting at 83410.00:
    # Bitstamp creates it, deletes it at the traded price, then changes the
    # resting order.
    normaliser, feed = loaded(), Feed()
    at = T0 + 2000
    events = []
    events += normaliser.apply(feed.message("created", 30, BUY, "83438.00", "0.00006053", at=at), 1)
    events += normaliser.apply(feed.message("deleted", 30, BUY, "83410.00", "0", "0.00006053", at=at), 1)
    events += normaliser.apply(feed.message("changed", 12, SELL, "83410.00", "0.49993947", "0.00006053", at=at), 1)
    # One Trade: on the resting order, at its price, signed by the aggressor.
    assert shapes(events) == [("TRADE", "BUY", 12, 8341000, 6053)]
    assert normaliser.book.orders[12] == (Side.SELL, 8341000, 49993947)
    assert 30 not in normaliser.book.orders and not normaliser.defects


def test_a_resting_order_filled_whole_is_a_trade_not_a_cancellation():
    normaliser, feed = loaded(), Feed()
    at = T0 + 2000
    normaliser.apply(feed.message("created", 31, SELL, "83300.00", "1.00000000", at=at), 1)
    normaliser.apply(feed.message("deleted", 31, SELL, "83400.00", "0", "1.00000000", at=at), 1)
    events = normaliser.apply(feed.message("deleted", 11, BUY, "83400.00", "0", "1.00000000", at=at), 1)
    assert shapes(events) == [("TRADE", "SELL", 11, 8340000, 100000000)]
    assert 11 not in normaliser.book.orders


def test_what_is_left_of_a_taker_rests_at_its_limit_when_the_next_order_arrives():
    # A buy of 0.8 at 83410.00 takes the 0.5 offered there; 0.3 is left.
    normaliser, feed = loaded(), Feed()
    at = T0 + 2000
    events = []
    events += normaliser.apply(feed.message("created", 32, BUY, "83410.00", "0.80000000", at=at), 1)
    events += normaliser.apply(feed.message("changed", 32, BUY, "83410.00", "0.30000000", "0.50000000", at=at), 1)
    events += normaliser.apply(feed.message("deleted", 12, SELL, "83410.00", "0", "0.50000000", at=at), 1)
    assert shapes(events) == [("TRADE", "BUY", 12, 8341000, 50000000)]
    following = normaliser.apply(feed.message("created", 33, SELL, "83500.00", "1.00000000", at=at), 2)
    assert shapes(following) == [("ADD", "BUY", 32, 8341000, 30000000), ("ADD", "SELL", 33, 8350000, 100000000)]
    assert not normaliser.book.crossed() and not normaliser.defects


def test_what_is_left_of_a_taker_that_is_cancelled_at_once_never_rests():
    # An immediate-or-cancel sell: two fills, then the rest deleted at its
    # limit price (the sequence of 21:36:23 UTC).
    normaliser = Normaliser(BTCUSD)
    normaliser.load(snapshot(bids=(("83407.08", "0.00058266", "11"), ("83407.08", "0.00049660", "13")), asks=()), 0)
    feed, at = Feed(), T0 + 2000
    events = []
    events += normaliser.apply(feed.message("created", 35, SELL, "83405.88", "0.06999994", at=at), 1)
    events += normaliser.apply(feed.message("changed", 35, SELL, "83407.08", "0.06941728", "0.00058266", at=at), 1)
    events += normaliser.apply(feed.message("deleted", 11, BUY, "83407.08", "0", "0.00058266", at=at), 1)
    events += normaliser.apply(feed.message("changed", 35, SELL, "83407.08", "0.06892068", "0.00049660", at=at), 1)
    events += normaliser.apply(feed.message("deleted", 13, BUY, "83407.08", "0", "0.00049660", at=at), 1)
    events += normaliser.apply(feed.message("deleted", 35, SELL, "83405.88", "0.06892068", at=at), 1)
    events += normaliser.flush(2)
    assert shapes(events) == [("TRADE", "SELL", 11, 8340708, 58266), ("TRADE", "SELL", 13, 8340708, 49660)]
    assert not normaliser.book.orders and not normaliser.defects


def test_a_message_about_an_order_never_seen_is_counted_and_changes_nothing():
    normaliser, feed = loaded(), Feed()
    assert normaliser.apply(feed.message("deleted", 99, BUY, "83000.00", "1.00000000", at=T0 + 2000), 1) == []
    assert normaliser.apply(feed.message("created", 11, BUY, "83400.00", "1.00000000", at=T0 + 2000), 1) == []
    assert normaliser.defects == {"unknown_order": 1, "duplicate_order": 1}


def test_messages_of_the_millisecond_of_the_snapshot_may_already_be_in_it():
    # The snapshot was taken at T0 + 0.4 ms; message times are cut to T0.
    normaliser = Normaliser(BTCUSD)
    normaliser.load(snapshot(at=T0 + 400), 0)
    feed = Feed()
    events = []
    # Already in the snapshot: the creation of 11, a fill that left 12 at 0.5,
    # the deletion of an order that is gone.
    events += normaliser.apply(feed.message("created", 11, BUY, "83400.00", "1.00000000", at=T0), 1)
    events += normaliser.apply(feed.message("changed", 12, SELL, "83410.00", "0.50000000", "0.10000000", at=T0), 1)
    events += normaliser.apply(feed.message("deleted", 98, BUY, "83000.00", "1.00000000", at=T0), 1)
    assert events == [] and not normaliser.defects
    # Not in it yet: applied.
    events = normaliser.apply(feed.message("created", 40, BUY, "83401.00", "0.20000000", at=T0), 1)
    assert shapes(events) == [("ADD", "BUY", 40, 8340100, 20000000)]
    # The next millisecond is strict again.
    normaliser.apply(feed.message("deleted", 97, BUY, "83000.00", "1.00000000", at=T0 + 1000), 1)
    assert normaliser.defects == {"unknown_order": 1}


def test_a_repriced_order_goes_to_the_back_of_its_new_price():
    normaliser, feed = loaded(), Feed()
    events = normaliser.apply(feed.message("changed", 11, BUY, "83401.00", "1.00000000", at=T0 + 2000), 1)
    assert shapes(events) == [("CANCEL", "BUY", 11, 8340000, 100000000), ("ADD", "BUY", 11, 8340100, 100000000)]


def test_the_events_of_a_normaliser_are_valid_for_a_strict_book():
    normaliser, feed = loaded(), Feed()
    at = T0 + 2000
    events = normaliser.dump(0)
    for message in (
        feed.message("created", 20, BUY, "83405.00", "0.30000000", at=at),
        feed.message("created", 32, BUY, "83410.00", "0.80000000", at=at),
        feed.message("changed", 32, BUY, "83410.00", "0.30000000", "0.50000000", at=at),
        feed.message("deleted", 12, SELL, "83410.00", "0", "0.50000000", at=at),
        feed.message("deleted", 20, BUY, "83405.00", "0.30000000", at=at + 1000),
    ):
        events += normaliser.apply(message, 1)
    replayed = Book()
    for event in events:
        replayed.apply(event)
    assert replayed.orders == normaliser.book.orders


# ── the recorder ─────────────────────────────────────────────────────────────


def recording(tmp_path, feed, check_interval=600.0):
    """A recorder that started from the default snapshot, taken at T0 + 5.4 ms
    and answered a second later: one message is from before, one from after."""
    recorder = Recorder(tmp_path, BTCUSD, now=T0 * 1000, check_interval=check_interval)
    recorder.on_message(feed.message("created", 11, BUY, "83400.00", "1.00000000", at=T0), T0 * 1000 + 30)
    recorder.on_message(feed.message("created", 20, BUY, "83405.00", "0.30000000", at=T0 + 10_000), T0 * 1000 + 40)
    recorder.on_snapshot(snapshot(at=T0 + 5400), ts_recv=T0 * 1000 + SECOND)
    return recorder


def test_a_recording_starts_from_a_snapshot_and_the_messages_that_followed_it(tmp_path):
    recorder = Recorder(tmp_path, BTCUSD, now=T0 * 1000)
    feed = Feed()
    assert not recorder.wants_snapshot(T0 * 1000 + 3 * SECOND)  # nothing buffered yet
    recorder.on_message(feed.message("created", 11, BUY, "83400.00", "1.00000000", at=T0), T0 * 1000 + 30)
    assert not recorder.wants_snapshot(T0 * 1000 + SECOND)  # the buffer must predate the snapshot
    assert recorder.wants_snapshot(T0 * 1000 + 3 * SECOND)
    recorder.on_message(feed.message("created", 20, BUY, "83405.00", "0.30000000", at=T0 + 10_000), T0 * 1000 + 40)
    recorder.on_snapshot(snapshot(at=T0 + 5400), ts_recv=T0 * 1000 + SECOND)
    assert recorder.live
    recorder.close()

    events = events_of(recorder.writer.path)
    assert recorder.writer.path == tmp_path / "bitstamp" / "btcusd" / "btcusd-2026-10-11.qmev"
    assert shapes(events) == [("CLEAR", "BUY", 0, 0, 0), ("ADD", "BUY", 11, 8340000, 100000000),
                              ("ADD", "SELL", 12, 8341000, 50000000), ("ADD", "BUY", 20, 8340500, 30000000)]
    assert [e.seq for e in events] == [1, 2, 3, 4]
    # Both clocks are kept: the exchange's, and when the message arrived.
    assert (events[3].ts, events[3].ts_recv) == ((T0 + 10_000) * 1000, T0 * 1000 + 40)

    sidecar = json.loads(recorder.writer.sidecar_path.read_text())
    assert (sidecar["kind"], sidecar["tick_size"], sidecar["lot_size"]) == ("l3", "0.01", "0.00000001")
    assert sidecar["events"] == 4 and sidecar["quality"]["syncs"] == 1 and "gaps" not in sidecar["quality"]


def test_a_snapshot_older_than_the_buffer_is_refused(tmp_path):
    recorder = Recorder(tmp_path, BTCUSD, now=T0 * 1000)
    recorder.on_message(Feed().message("created", 20, BUY, "83405.00", "0.30000000", at=T0 + 10_000), T0 * 1000)
    recorder.on_snapshot(snapshot(at=T0 + 5400), ts_recv=T0 * 1000 + SECOND)
    assert not recorder.live and recorder.writer.quality["snapshots_too_old"] == 1
    assert recorder.writer.events == 0


def test_a_message_that_does_not_follow_the_previous_one_is_a_hole(tmp_path):
    feed = Feed()
    recorder = recording(tmp_path, feed)
    feed.count += 1  # a message is lost
    recorder.on_message(feed.message("created", 21, BUY, "83406.00", "0.10000000", at=T0 + 20_000), T0 * 1000 + 50)
    assert not recorder.live and recorder.writer.quality["chain_breaks"] == 1
    # Nothing is written until a new snapshot; then the numbering skips one
    # and the stream goes on with a Clear and the book.
    recorder.on_message(feed.message("created", 22, BUY, "83407.00", "0.10000000", at=T0 + 3_000_000), T0 * 1000 + 60)
    later = snapshot(at=T0 + 2_500_400, bids=(("83400.00", "1.00000000", "11"), ("83406.00", "0.10000000", "21")))
    recorder.on_snapshot(later, ts_recv=T0 * 1000 + 4 * SECOND)
    recorder.close()

    events = events_of(recorder.writer.path)
    assert [e.seq for e in events] == [1, 2, 3, 4, 6, 7, 8, 9, 10]
    assert shapes(events[4:]) == [("CLEAR", "BUY", 0, 0, 0), ("ADD", "BUY", 11, 8340000, 100000000),
                                  ("ADD", "BUY", 21, 8340600, 10000000), ("ADD", "SELL", 12, 8341000, 50000000),
                                  ("ADD", "BUY", 22, 8340700, 10000000)]
    report = verify(recorder.writer.path)
    assert (report["gaps"], report["missing"], report["invalid_events"], report["ok"]) == (1, 1, 0, True)
    assert recorder.writer.quality["gaps"] == 1


def test_a_later_snapshot_that_matches_is_kept_as_a_checkpoint(tmp_path):
    feed = Feed()
    recorder = recording(tmp_path, feed, check_interval=5.0)
    assert not recorder.wants_snapshot(T0 * 1000 + 3 * SECOND)
    assert recorder.wants_snapshot(T0 * 1000 + 7 * SECOND)
    # Order 23 arrives after the snapshot was taken: the book has moved on,
    # and that order is left out of the comparison.
    recorder.on_message(feed.message("created", 23, BUY, "83300.00", "0.10000000", at=T0 + 6_500_000), T0 * 1000 + 70)
    published = snapshot(at=T0 + 6_000_400, bids=(("83400.00", "1.00000000", "11"), ("83405.00", "0.30000000", "20")))
    recorder.on_snapshot(published, ts_recv=T0 * 1000 + 7 * SECOND)
    recorder.on_message(feed.message("created", 24, BUY, "83301.00", "0.10000000", at=T0 + 7_500_000), T0 * 1000 + 80)
    recorder.close()
    assert recorder.live and recorder.writer.quality["checkpoints_ok"] == 1

    report = verify(recorder.writer.path)
    assert report["checkpoints"] == {"total": 1, "matched": 1, "failed": 0, "outside_file": 0, "wrong_orders": 0}
    assert report["ok"] and report["by_type"] == {"add": 5, "clear": 1}


def test_a_later_snapshot_that_differs_sends_the_recorder_back_to_the_start(tmp_path):
    feed = Feed()
    recorder = recording(tmp_path, feed, check_interval=5.0)
    # The exchange shows 0.9 on order 11, which no message has touched.
    published = snapshot(at=T0 + 6_000_400, bids=(("83400.00", "0.90000000", "11"), ("83405.00", "0.30000000", "20")))
    recorder.on_snapshot(published, ts_recv=T0 * 1000 + 7 * SECOND)
    assert not recorder.live
    assert recorder.writer.quality["checkpoints_failed"] == 1 and recorder.writer.quality["resyncs"] == 1
    recorder.on_message(feed.message("created", 24, BUY, "83301.00", "0.10000000", at=T0 + 7_500_000), T0 * 1000 + 80)
    recorder.close()

    # The replay finds the same: the file is wrong at that checkpoint.
    report = verify(recorder.writer.path)
    assert report["checkpoints"]["failed"] == 1 and report["checkpoints"]["wrong_orders"] == 1
    assert not report["ok"]


def test_a_new_day_starts_a_file_that_replays_on_its_own(tmp_path):
    feed = Feed()
    recorder = recording(tmp_path, feed)
    midnight = T0 + 3 * 3600 * 1_000_000  # 00:35:45 UTC, the next day
    recorder.on_message(feed.message("deleted", 20, BUY, "83405.00", "0.30000000", at=midnight), midnight * 1000 + 30)
    recorder.close()

    first = json.loads((tmp_path / "bitstamp" / "btcusd" / "btcusd-2026-10-11.json").read_text())
    assert first["closed"] is True and first["events"] == 4
    assert recorder.writer.day == date(2026, 10, 12)
    events = events_of(recorder.writer.path)
    assert [e.seq for e in events] == [1, 2, 3, 4, 5]
    assert shapes(events) == [("CLEAR", "BUY", 0, 0, 0), ("ADD", "BUY", 11, 8340000, 100000000),
                              ("ADD", "SELL", 12, 8341000, 50000000), ("ADD", "BUY", 20, 8340500, 30000000),
                              ("CANCEL", "BUY", 20, 8340500, 30000000)]
    assert verify(recorder.writer.path)["ok"]


def test_a_restart_resumes_the_file_of_the_day_after_a_hole(tmp_path):
    recording(tmp_path, Feed()).close()
    path = tmp_path / "bitstamp" / "btcusd" / "btcusd-2026-10-11.qmev"
    with open(path, "ab") as out:
        out.write(b"\x00" * 17)  # a record cut short by a crash

    feed = Feed()
    recorder = Recorder(tmp_path, BTCUSD, now=T0 * 1000 + 60 * SECOND)
    assert (recorder.writer.events, recorder.writer.seq) == (4, 4)
    recorder.on_message(feed.message("created", 25, BUY, "83300.00", "0.10000000", at=T0 + 60_000_000),
                        T0 * 1000 + 60 * SECOND)
    recorder.on_snapshot(snapshot(at=T0 + 61_000_400), ts_recv=T0 * 1000 + 62 * SECOND)
    recorder.close()

    events = events_of(path)
    assert [e.seq for e in events] == [1, 2, 3, 4, 6, 7, 8]
    assert events[4].type is EventType.CLEAR
    sidecar = json.loads(recorder.writer.sidecar_path.read_text())
    assert sidecar["quality"]["gaps"] == 1 and sidecar["quality"]["syncs"] == 2


CLEAR = Event(1, 1, 0, 0, 0, 0, EventType.CLEAR, Side.BUY)


@pytest.mark.parametrize("zeros", [50, 20, 50 + 20, 70_000 * 50])
def test_the_zeros_a_power_cut_left_do_not_restart_the_numbering(tmp_path, zeros):
    # #126, as in the file of 11 December 2026.
    day = date(2026, 10, 11)
    writer = DayWriter(tmp_path, BTCUSD, day)
    writer.write([CLEAR, Event(2, 2, 0, 11, 8340000, 100, EventType.ADD, Side.BUY)])
    writer.close()
    with open(writer.path, "ab") as events:
        events.write(b"\x00" * zeros)

    writer = DayWriter(tmp_path, BTCUSD, day)
    assert (writer.events, writer.seq, writer.last_ts_recv) == (2, 2, 2)
    writer.gap()
    writer.write([Event(3, 3, 0, 0, 0, 0, EventType.CLEAR, Side.BUY)])
    writer.close()
    assert [event.seq for event in events_of(writer.path)] == [1, 2, 4]
    report = verify(writer.path)
    assert (report["ok"], report["gaps"], report["out_of_order"]) == (True, 1, 0)


@pytest.mark.parametrize("blocks", range(1, 26))
def test_a_record_torn_at_the_edge_of_a_block_goes_with_the_zeros(tmp_path, blocks):
    # The blocks after these are lost. 25 blocks: every place in a record where the edge can fall.
    day = date(2026, 10, 11)
    writer = DayWriter(tmp_path, BTCUSD, day)
    writer.seq = 34_000_000  # as on a real day: a number cut in two is a smaller one, not 0
    big = 2 ** 62 + 1
    writer.write([Event(big, big, 0, big, big, big, EventType.CLEAR, Side.SELL)] * 2100)
    writer.close()
    kept = writer.path.read_bytes()[:4096 * blocks]
    writer.path.write_bytes(kept + b"\x00" * 4096)

    writer = DayWriter(tmp_path, BTCUSD, day)
    writer.close()
    whole = (len(kept) - 8) // 50
    assert (writer.events, writer.seq) == (whole, 34_000_000 + whole)
    assert writer.path.read_bytes() == kept[:8 + whole * 50]


def test_the_zeros_left_in_a_day_already_closed_are_not_compressed(tmp_path):
    # A power cut just after midnight: the sidecar is on the disk, the last events are not.
    day = date(2026, 10, 11)
    writer = DayWriter(tmp_path, BTCUSD, day)
    writer.write([CLEAR, Event(2, 2, 0, 11, 8340000, 100, EventType.ADD, Side.BUY)])
    writer.close(closed=True)
    assert unsettled_days(tmp_path, BTCUSD, date(2026, 10, 12)) == []
    raw = writer.path.read_bytes()
    writer.path.write_bytes(raw[:-50] + b"\x00" * 50)

    assert settle(tmp_path, BTCUSD, date(2026, 10, 12)) == []
    tidy(tmp_path, date(2026, 10, 12))
    sidecar = json.loads(writer.sidecar_path.read_text())
    assert (sidecar["closed"], sidecar["events"], sidecar["last_seq"]) == (True, 1, 1)
    assert lzma.decompress(events_file(stem_of(writer.path)).read_bytes()) == raw[:-50]
    assert unsettled_days(tmp_path, BTCUSD, date(2026, 10, 12)) == []


@pytest.mark.parametrize("header", [b"QMEV\x01\x00\x00\x00", b"\x00" * 8])
def test_a_file_of_zeros_only_starts_again(tmp_path, header):
    day = date(2026, 10, 11)
    path = DayWriter(tmp_path, BTCUSD, day).path
    path.write_bytes(header + b"\x00" * 170)
    writer = DayWriter(tmp_path, BTCUSD, day)
    writer.gap()
    writer.write([CLEAR])
    writer.close()
    assert [event.seq for event in events_of(path)] == [1]


def test_the_clock_is_measured_on_every_message(tmp_path):
    recorder = recording(tmp_path, Feed())
    quality = recorder.writer.quality
    # Message 11 was dropped (before the snapshot); message 20 arrived 40 ns
    # after T0 with an exchange time of T0 + 10 ms.
    assert quality["latency_count"] == 1
    assert quality["latency_ns_min"] == quality["latency_ns_max"] == 40 - 10_000_000
    assert quality["negative_latency"] == 1


# ── verification ─────────────────────────────────────────────────────────────


def test_verify_counts_the_events_a_strict_book_would_refuse(tmp_path):
    writer = DayWriter(tmp_path, BTCUSD, date(2026, 10, 11))
    writer.write([
        Event(1, 1, 0, 0, 0, 0, EventType.CLEAR, Side.BUY),
        Event(2, 2, 0, 11, 8340000, 100, EventType.ADD, Side.BUY),
        Event(3, 3, 0, 11, 8340000, 100, EventType.ADD, Side.BUY),      # already resting
        Event(4, 4, 0, 11, 8340000, 150, EventType.CANCEL, Side.BUY),   # more than what rests
        Event(5, 5, 0, 12, 8339000, 100, EventType.ADD, Side.SELL),     # crosses the bid
    ])
    writer.close()
    report = verify(writer.path)
    assert (report["events"], report["invalid_events"], report["crossed"], report["ok"]) == (5, 2, 1, False)


def test_verify_refuses_a_file_that_is_not_an_event_file(tmp_path):
    path = tmp_path / "day.qmev"
    path.write_bytes(b"not an event file")
    with pytest.raises(ValueError):
        verify(path)


# ── the catalogue ────────────────────────────────────────────────────────────


def test_the_catalogue_describes_each_day_file_from_its_sidecar(tmp_path):
    recorder = recording(tmp_path, Feed())
    recorder.close()
    rows = scan(tmp_path)
    assert len(rows) == 1
    row = dict(zip(CaptureCatalogue.table.column_names, rows[0]))
    assert (row["venue"], row["pair"], row["date"], row["kind"]) == ("bitstamp", "btcusd", date(2026, 10, 11), "l3")
    assert row["path"] == "bitstamp/btcusd/btcusd-2026-10-11.qmev"
    assert (row["price_decimals"], row["qty_decimals"]) == (2, 8)
    assert (row["events"], row["bytes"], row["gaps"], row["defects"]) == (4, 8 + 4 * 50, 0, 0)
    assert row["first_ts_recv"].isoformat().startswith("2026-10-11T21:35:46")
    assert row["closed"] is False


def test_the_catalogue_source_reads_the_capture_directory(tmp_path, monkeypatch):
    from data_ingest.core.source import Window
    from data_ingest.sources import capture_catalogue

    recording(tmp_path, Feed()).close()
    (tmp_path / "bitstamp" / "btcusd" / "broken.json").write_text("{")
    monkeypatch.setattr(capture_catalogue, "CAPTURE_DIR", tmp_path)
    frame = CaptureCatalogue().fetch(Window.everything())
    assert list(frame.columns) == CaptureCatalogue.table.column_names
    assert len(frame) == 1 and frame.iloc[0]["events"] == 4
    monkeypatch.setattr(capture_catalogue, "CAPTURE_DIR", tmp_path / "nothing-here")
    assert CaptureCatalogue().fetch(Window.everything()).empty


# ── compression and retention ────────────────────────────────────────────────


def catalogue(tmp_path):
    return [dict(zip(CaptureCatalogue.table.column_names, row)) for row in scan(tmp_path)]


def test_a_day_that_is_over_is_compressed_and_reads_the_same(tmp_path):
    recorder = recording(tmp_path, Feed(), check_interval=1.0)
    bids = (("83400.00", "1.00000000", "11"), ("83405.00", "0.30000000", "20"))
    recorder.on_snapshot(snapshot(at=T0 + 2_000_000, bids=bids), ts_recv=T0 * 1000 + 3 * SECOND)
    recorder.close()
    path = recorder.writer.path
    raw, report = path.read_bytes(), verify(path)
    assert report["checkpoints"]["matched"] == 1

    assert tidy(tmp_path, today=date(2026, 10, 12)) == {"compressed": 1, "removed": 0}
    packed = events_file(stem_of(path))
    assert not path.exists() and packed.name == "btcusd-2026-10-11.qmev.xz"
    # `xz -d` gives back the file quant-microstructure reads.
    assert lzma.decompress(packed.read_bytes()) == raw
    assert verify(packed) == report

    (row,) = catalogue(tmp_path)
    assert row["path"] == "bitstamp/btcusd/btcusd-2026-10-11.qmev.xz" and row["bytes"] == packed.stat().st_size
    # The service stopped before midnight and never closed the day itself.
    assert row["closed"] is True and row["events"] == 4
    assert tidy(tmp_path, today=date(2026, 10, 12)) == {"compressed": 0, "removed": 0}


def test_the_day_being_recorded_is_never_compressed(tmp_path):
    recorder = recording(tmp_path, Feed())
    recorder.close()
    nothing = {"compressed": 0, "removed": 0}
    assert tidy(tmp_path, today=date(2026, 10, 11), max_bytes=1) == nothing
    # After a night without the feed, the recorder still holds yesterday's file.
    assert tidy(tmp_path, today=date(2026, 10, 12), busy={recorder.writer.path}, max_bytes=1) == nothing
    assert recorder.writer.path.exists()


def test_the_oldest_days_go_when_the_recordings_outgrow_their_budget(tmp_path):
    for day in (9, 10, 11):
        writer = DayWriter(tmp_path, BTCUSD, date(2026, 10, day))
        writer.write([Event(1, 1, 0, 0, 0, 0, EventType.CLEAR, Side.BUY),
                      Event(2, 2, 0, 11, 8340000, 100, EventType.ADD, Side.BUY)])
        writer.checkpoint(snapshot())
        writer.close(closed=True)
    today = date(2026, 10, 11)
    assert tidy(tmp_path, today) == {"compressed": 2, "removed": 0}
    weight = sum(path.stat().st_size for path in tmp_path.rglob("*") if path.is_file())

    assert tidy(tmp_path, today, max_bytes=weight) == {"compressed": 0, "removed": 0}
    assert tidy(tmp_path, today, max_bytes=weight - 1) == {"compressed": 0, "removed": 1}
    names = sorted(path.name for path in tmp_path.rglob("*") if path.is_file())
    # The events and the checkpoints of the 9th are gone, its sidecar stays.
    assert names == ["btcusd-2026-10-09.json",
                     "btcusd-2026-10-10.checkpoints.gz", "btcusd-2026-10-10.json", "btcusd-2026-10-10.qmev.xz",
                     "btcusd-2026-10-11.checkpoints.gz", "btcusd-2026-10-11.json", "btcusd-2026-10-11.qmev"]
    oldest = catalogue(tmp_path)[0]
    assert (oldest["date"], oldest["path"], oldest["bytes"]) == (date(2026, 10, 9), None, None)
    assert oldest["events"] == 2 and oldest["closed"] is True

    # However small the budget, the day being recorded stays.
    assert tidy(tmp_path, today, max_bytes=1) == {"compressed": 0, "removed": 1}
    assert events_file(stem_of(writer.path)) == writer.path


def recorded_days(root, days):
    """The event files of these days of October 2026, not compressed yet."""
    paths = []
    for day in days:
        writer = DayWriter(root, BTCUSD, date(2026, 10, day))
        writer.write([Event(1, 1, 0, 0, 0, 0, EventType.CLEAR, Side.BUY)])
        writer.close(closed=True)
        paths.append(writer.path)
    return paths


class FullDisk:
    """`lzma.open` on a full disk: the file is created, nothing can be written to it."""

    def __init__(self, path, *args, **kwargs):
        path.touch()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def write(self, data):
        raise OSError(28, "No space left on device")


@pytest.mark.parametrize("limits, left", [
    ({"max_bytes": 5, "max_days": 14}, []),
    ({"max_days": 14}, list(range(7, 21))),
    ({"max_bytes": 5}, []),
    ({}, list(range(1, 21))),
])
def test_a_full_disk_does_not_stop_what_makes_room_on_it(tmp_path, monkeypatch, limits, left):
    # #127: 19 days compressed, one that cannot be, the disk being full.
    today = date(2026, 10, 21)
    recorded_days(tmp_path, range(1, 20))
    tidy(tmp_path, today)
    (raw,) = recorded_days(tmp_path, [20])
    before = raw.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(lzma, "open", FullDisk)
        assert tidy(tmp_path, today, **limits) == {"compressed": 0, "removed": 20 - len(left)}
    kept = sorted(path.name for path in tmp_path.rglob("*.qmev*"))
    # The unfinished copy is gone as well.
    assert kept == [f"btcusd-2026-10-{day:02d}.qmev" + (".xz" if day < 20 else "") for day in left]
    if left:
        assert raw.read_bytes() == before
        assert tidy(tmp_path, today) == {"compressed": 1, "removed": 0}  # there is room again


def test_a_day_that_cannot_be_compressed_does_not_keep_the_others_from_it(tmp_path, monkeypatch):
    first, second = recorded_days(tmp_path, [9, 10])
    real = lzma.open
    monkeypatch.setattr(lzma, "open", lambda path, *args, **kwargs:
                        (FullDisk if "10-09" in path.name else real)(path, *args, **kwargs))
    assert tidy(tmp_path, date(2026, 10, 11)) == {"compressed": 1, "removed": 0}
    assert first.exists() and not second.exists()


def test_a_day_that_cannot_be_removed_does_not_keep_the_budget_from_the_others(tmp_path, monkeypatch):
    today = date(2026, 10, 21)
    recorded_days(tmp_path, [9, 10, 11])
    tidy(tmp_path, today)
    unlink = Path.unlink

    def refused(self, *args, **kwargs):
        if "2026-10-09" in self.name:
            raise PermissionError(1, "Operation not permitted")
        unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refused)
    assert tidy(tmp_path, today, max_bytes=5) == {"compressed": 0, "removed": 2}
    assert [path.name for path in tmp_path.rglob("*.qmev*")] == ["btcusd-2026-10-09.qmev.xz"]


def test_the_copy_is_on_the_disk_before_the_original_goes(tmp_path, monkeypatch):
    # #137: without that, a power cut could leave an empty copy and no original.
    (path,) = recorded_days(tmp_path, [9])
    raw, done = path.read_bytes(), []
    fsync, replace, unlink = os.fsync, os.replace, Path.unlink

    def synced(descriptor):
        target = Path(os.readlink(f"/proc/self/fd/{descriptor}"))
        if target.is_file():
            assert lzma.decompress(target.read_bytes()) == raw  # whole by then
        done.append(("sync", target.name))
        fsync(descriptor)

    def replaced(source, target):
        done.append(("rename", target.name))
        replace(source, target)

    def unlinked(self, *args, **kwargs):
        done.append(("remove", self.name))
        unlink(self, *args, **kwargs)

    monkeypatch.setattr(os, "fsync", synced)
    monkeypatch.setattr(os, "replace", replaced)
    monkeypatch.setattr(Path, "unlink", unlinked)
    tidy(tmp_path, date(2026, 10, 10))
    packed = path.name + ".xz"
    assert done == [("sync", packed + ".tmp"), ("rename", packed), ("sync", "btcusd"), ("remove", path.name)]


@pytest.mark.parametrize("failing", [1, 2])
def test_the_original_stays_when_the_copy_cannot_reach_the_disk(tmp_path, monkeypatch, failing):
    (path,) = recorded_days(tmp_path, [9])
    raw, calls = path.read_bytes(), []

    def fsync(descriptor):
        calls.append(descriptor)
        if len(calls) == failing:
            raise OSError(5, "Input/output error")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fsync)
        assert tidy(tmp_path, date(2026, 10, 10)) == {"compressed": 0, "removed": 0}
    assert path.read_bytes() == raw and not list(tmp_path.rglob("*.tmp"))
    assert tidy(tmp_path, date(2026, 10, 10)) == {"compressed": 1, "removed": 0}
    assert lzma.decompress(events_file(stem_of(path)).read_bytes()) == raw


def test_a_day_is_weighed_against_the_budget_once_compressed(tmp_path):
    recorded_days(tmp_path, [9])
    tidy(tmp_path, date(2026, 10, 10))
    writer = DayWriter(tmp_path, BTCUSD, date(2026, 10, 10))
    writer.write([Event(1, 1, 0, 0, 0, 0, EventType.CLEAR, Side.BUY)] * 1000)
    writer.close(closed=True)
    # The plain file alone is over the budget; compressed, both days fit.
    assert tidy(tmp_path, date(2026, 10, 11), max_bytes=20_000) == {"compressed": 1, "removed": 0}


def test_what_a_killed_compression_left_goes(tmp_path):
    (path,) = recorded_days(tmp_path, [9])
    # Of the 8th nothing else is left: no later compression would overwrite it.
    for day in ("08", "09"):
        path.with_name(f"btcusd-2026-10-{day}.qmev.xz.tmp").write_bytes(b"cut")
    tidy(tmp_path, date(2026, 10, 10))
    assert [found.name for found in tmp_path.rglob("*.qmev*")] == ["btcusd-2026-10-09.qmev.xz"]


# ── bars ─────────────────────────────────────────────────────────────────────

#: 2026-10-11 21:36:00 UTC, in nanoseconds: the start of a minute.
M0 = (T0 + 15_000_000) * 1000


def day_with_two_minutes(tmp_path):
    """A book of 1.00 / 1.04, an order that narrows the spread for twenty
    seconds, one trade a minute, and a hole in the second minute."""
    def at(seconds, order_id, price, qty, kind, side, recv=None):
        ts = M0 + seconds * SECOND
        return Event(ts, ts + 7 if recv is None else recv, 0, order_id, price, qty, kind, side)

    writer = DayWriter(tmp_path, BTCUSD, date(2026, 10, 11))
    writer.write([
        at(1, 0, 0, 0, EventType.CLEAR, Side.BUY, recv=1),
        at(1, 11, 100, 10, EventType.ADD, Side.BUY, recv=1),
        at(1, 12, 104, 10, EventType.ADD, Side.SELL, recv=1),
        at(31, 13, 102, 5, EventType.ADD, Side.BUY),
        at(41, 12, 104, 4, EventType.TRADE, Side.BUY),
        at(51, 13, 102, 5, EventType.CANCEL, Side.BUY),
        at(70, 11, 100, 2, EventType.TRADE, Side.SELL),
    ])
    writer.gap()
    writer.write([
        at(90, 0, 0, 0, EventType.CLEAR, Side.BUY, recv=2),
        at(90, 21, 99, 1, EventType.ADD, Side.BUY, recv=2),
        at(90, 22, 101, 1, EventType.ADD, Side.SELL, recv=2),
    ])
    writer.close()
    return writer.path


def test_a_bar_holds_the_trades_the_top_of_book_and_the_spread_of_its_minute(tmp_path):
    path = day_with_two_minutes(tmp_path)
    first, second = (dict(zip(COLUMNS, bar)) for bar in minute_bars(path, price_decimals=2, qty_decimals=8))

    assert first["ts"] == datetime(2026, 10, 11, 21, 36, tzinfo=timezone.utc)
    assert (first["open"], first["high"], first["low"], first["close"]) == pytest.approx((1.04, 1.04, 1.04, 1.04))
    # A buyer lifted the offer: all of the volume is bought.
    assert (first["volume"], first["buy_volume"], first["sell_volume"]) == pytest.approx((4e-8, 4e-8, 0))
    assert (first["trades"], first["vwap"]) == (1, pytest.approx(1.04))
    assert (first["bid"], first["ask"]) == pytest.approx((1.00, 1.04))
    # 4 ticks for 30 s, 2 for 20 s, 4 again for the last 9 s: known from second 1.
    assert first["quoted_seconds"] == pytest.approx(59)
    assert first["spread_mean"] == pytest.approx((4 * 30 + 2 * 20 + 4 * 9) / 59 * 0.01)
    # The two orders of the first book are not orders that arrived.
    assert (first["adds"], first["cancels"], first["gaps"]) == (1, 1, 0)

    assert second["ts"] == datetime(2026, 10, 11, 21, 37, tzinfo=timezone.utc)
    assert (second["open"], second["close"], second["sell_volume"]) == pytest.approx((1.00, 1.00, 2e-8))
    # From the trade to the fresh book the feed had a hole: no spread there.
    assert (second["gaps"], second["quoted_seconds"]) == (1, pytest.approx(10))
    assert second["spread_mean"] == pytest.approx(0.04)
    assert (second["bid"], second["ask"], second["adds"]) == (pytest.approx(0.99), pytest.approx(1.01), 0)


def test_bars_read_a_day_being_written_and_a_compressed_one(tmp_path):
    path = day_with_two_minutes(tmp_path)
    whole = minute_bars(path, 2, 8)
    with open(path, "ab") as out:
        out.write(b"\x00" * 17)  # a record the capture has only half flushed
    assert minute_bars(path, 2, 8) == whole
    with pytest.raises(ValueError, match="truncated"):
        verify(path)

    path.write_bytes(path.read_bytes()[:-17])
    tidy(tmp_path, today=date(2026, 10, 12))
    assert minute_bars(events_file(stem_of(path)), 2, 8) == whole


def test_a_minute_without_a_trade_has_a_bar_without_prices(tmp_path):
    recorder = recording(tmp_path, Feed())
    recorder.close()
    (bar,) = (dict(zip(COLUMNS, bar)) for bar in minute_bars(recorder.writer.path, 2, 8))
    assert bar["open"] is None and bar["vwap"] is None and (bar["volume"], bar["trades"]) == (0, 0)
    assert (bar["bid"], bar["ask"], bar["adds"]) == (pytest.approx(83405.0), pytest.approx(83410.0), 1)


def test_the_bars_source_replays_the_days_of_its_window(tmp_path, monkeypatch):
    from data_ingest.core.source import Window
    from data_ingest.sources import microstructure_bars

    path = day_with_two_minutes(tmp_path)
    (tmp_path / "bitstamp" / "btcusd" / "broken.json").write_text("{")
    monkeypatch.setattr(microstructure_bars, "CAPTURE_DIR", tmp_path)
    source = MicrostructureBars()
    frame = source.fetch(Window.everything())
    assert list(frame.columns) == source.table.column_names and len(frame) == 2
    assert frame.iloc[0][["venue", "pair", "date"]].tolist() == ["bitstamp", "btcusd", date(2026, 10, 11)]
    assert frame.iloc[0]["trades"] == 1 and frame.iloc[1]["gaps"] == 1

    assert len(source.fetch(Window(start=date(2026, 10, 11), end=date(2026, 10, 12)))) == 2
    assert source.fetch(Window(start=date(2026, 10, 12), end=date(2026, 10, 12))).empty
    # A day whose events were removed keeps the bars it already has: nothing to replay.
    path.unlink()
    assert source.fetch(Window.everything()).empty


def test_a_minute_is_never_in_the_bars_of_two_days(tmp_path, monkeypatch):
    from data_ingest.core.source import Window
    from data_ingest.sources import microstructure_bars

    feed = Feed()
    recorder = recording(tmp_path, feed)
    midnight = T0 + 3 * 3600 * 1_000_000  # 00:35:45 UTC, the next day
    recorder.on_message(feed.message("deleted", 20, BUY, "83405.00", "0.30000000", at=midnight), midnight * 1000 + 30)
    recorder.close()
    # The file of the 12th starts with the book as the 11th left it, at 21:35.
    assert [bar[0].day for bar in minute_bars(recorder.writer.path, 2, 8)] == [11, 12]

    monkeypatch.setattr(microstructure_bars, "CAPTURE_DIR", tmp_path)
    frame = MicrostructureBars().fetch(Window.everything())
    assert [(row.date.day, row.ts.day, row.ts.hour, row.cancels) for row in frame.itertuples()] == [
        (11, 11, 21, 0), (12, 12, 0, 1)]


# ── daily costs ──────────────────────────────────────────────────────────────


def test_the_costs_of_a_day_are_its_spreads_and_what_it_traded(tmp_path):
    costs = dict(zip(COST_COLUMNS, day_costs(day_with_two_minutes(tmp_path), date(2026, 10, 11), 2, 8)))

    assert (costs["events"], costs["gaps"]) == (10, 1)
    # 4 ticks for 30 s, 2 for 20 s, 4 for 19 s; from the last trade to the
    # fresh book the feed had a hole, and after it nothing more happened.
    assert costs["quoted_seconds"] == pytest.approx(69)
    assert costs["quoted_spread_mean"] == pytest.approx((4 * 49 + 2 * 20) / 69 * 0.01)
    assert costs["quoted_spread_median"] == pytest.approx(0.04)
    assert costs["quoted_spread_rel_mean"] == pytest.approx((4 / 102 * 49 + 2 / 103 * 20) / 69)
    assert (costs["trades"], costs["fills"]) == (2, 2)
    assert (costs["volume"], costs["notional"]) == pytest.approx((6e-8, (1.04 * 4 + 1.00 * 2) * 1e-8))
    # The buyer paid 1 tick over a mid of 103, the seller 2 under a mid of 102.
    assert costs["effective_trades"] == 2
    assert costs["effective_half_spread"] == pytest.approx(0.015)
    assert costs["effective_half_spread_rel"] == pytest.approx((1 / 103 + 2 / 102) / 2)


def test_the_fills_of_one_aggressive_order_are_one_trade_against_the_mid_before_it(tmp_path):
    def at(seconds, seq, order_id, price, qty, kind, side):
        ts = M0 + seconds * SECOND
        return Event(ts, ts, seq, order_id, price, qty, kind, side)

    writer = DayWriter(tmp_path, BTCUSD, date(2026, 10, 11))
    writer.write([
        at(1, 0, 0, 0, 0, EventType.CLEAR, Side.BUY),
        at(1, 0, 11, 100, 10, EventType.ADD, Side.BUY),
        at(1, 0, 12, 102, 1, EventType.ADD, Side.SELL),
        at(1, 0, 13, 105, 3, EventType.ADD, Side.SELL),
        # A buyer takes the 102 offer and part of the 105 one.
        at(5, 0, 12, 102, 1, EventType.TRADE, Side.BUY),
        at(5, 0, 13, 105, 1, EventType.TRADE, Side.BUY),
    ])
    writer.close()
    costs = dict(zip(COST_COLUMNS, day_costs(writer.path, date(2026, 10, 11), 2, 8)))
    assert (costs["trades"], costs["fills"], costs["effective_trades"]) == (1, 2, 1)
    # At 103.5 for a mid of 101 before the first fill.
    assert costs["effective_half_spread"] == pytest.approx(0.025)


def test_the_costs_of_a_day_leave_out_what_its_file_holds_of_the_day_before(tmp_path):
    feed = Feed()
    recorder = recording(tmp_path, feed)
    midnight = T0 + 3 * 3600 * 1_000_000  # 00:35:45 UTC, the next day
    recorder.on_message(feed.message("deleted", 20, BUY, "83405.00", "0.30000000", at=midnight), midnight * 1000 + 30)
    recorder.close()
    costs = dict(zip(COST_COLUMNS, day_costs(recorder.writer.path, date(2026, 10, 12), 2, 8)))
    # The book as the 11th left it held from midnight to 00:35:45.
    assert costs["events"] == 1
    assert costs["quoted_seconds"] == pytest.approx(35 * 60 + 45, abs=0.01)
    assert costs["quoted_spread_median"] == pytest.approx(5.0)


def test_the_costs_source_measures_the_days_that_are_over(tmp_path, monkeypatch):
    from data_ingest.core.source import Window
    from data_ingest.sources import microstructure_costs

    path = day_with_two_minutes(tmp_path)
    (tmp_path / "bitstamp" / "btcusd" / "broken.json").write_text("{")
    monkeypatch.setattr(microstructure_costs, "CAPTURE_DIR", tmp_path)
    source = MicrostructureCosts()
    frame = source.fetch(Window.everything(), today=date(2026, 10, 12))
    assert list(frame.columns) == source.table.column_names and len(frame) == 1
    assert frame.iloc[0][["venue", "pair", "date", "trades"]].tolist() == ["bitstamp", "btcusd", date(2026, 10, 11), 2]
    # The day in progress is not one yet; a window after the day reads nothing.
    assert source.fetch(Window.everything(), today=date(2026, 10, 11)).empty
    assert source.fetch(Window(start=date(2026, 10, 12), end=date(2026, 10, 13)), today=date(2026, 10, 13)).empty
    # A day whose events were removed keeps the row it already has.
    path.unlink()
    assert source.fetch(Window.everything(), today=date(2026, 10, 12)).empty


# ── the command line ─────────────────────────────────────────────────────────


def test_the_command_records_every_pair_it_is_given(tmp_path, monkeypatch):
    from data_ingest import cli
    from data_ingest.capture import service

    seen = {}

    async def fake_run(root, pairs, check_interval, max_bytes, max_days, port):
        seen.update(root=root, pairs=pairs, check_interval=check_interval, max_bytes=max_bytes, max_days=max_days,
                    port=port)

    monkeypatch.setattr(service, "run", fake_run)
    assert cli.main(["capture", "--pair", "btcusd,nearusd", "--dir", str(tmp_path), "--max-gb", "1.5",
                     "--max-days", "14", "--port", "8080"]) == 0
    assert seen == {"root": tmp_path, "pairs": ["btcusd", "nearusd"], "check_interval": 600.0,
                    "max_bytes": 1_500_000_000, "max_days": 14, "port": 8080}


# ── live ─────────────────────────────────────────────────────────────────────


@pytest.mark.network
def test_live_feed_replays_to_the_book_the_exchange_publishes(tmp_path):
    async def record():
        try:
            async with asyncio.timeout(35):
                await run(tmp_path, ["btcusd", "nearusd"], check_interval=8.0)
        except TimeoutError:
            pass

    asyncio.run(record())
    (path,) = tmp_path.glob("bitstamp/btcusd/*.qmev")
    report = verify(path)
    assert report["events"] > 5000 and report["invalid_events"] == 0
    assert report["checkpoints"]["matched"] >= 1 and report["checkpoints"]["failed"] == 0
    sidecar = json.loads(path.with_suffix(".json").read_text())
    assert not sidecar["quality"].get("unknown_order") and not sidecar["quality"].get("duplicate_order")
    # The second pair is recorded by the same service, in its own files.
    (other,) = tmp_path.glob("bitstamp/nearusd/*.qmev")
    report = verify(other)
    assert report["events"] > 300 and report["invalid_events"] == 0 and report["checkpoints"]["failed"] == 0


def test_days_older_than_the_retention_go(tmp_path):
    for day in (9, 10, 11, 12):
        writer = DayWriter(tmp_path, BTCUSD, date(2026, 10, day))
        writer.write([Event(1, 1, 0, 0, 0, 0, EventType.CLEAR, Side.BUY)])
        writer.checkpoint(snapshot())
        writer.close(closed=True)
    today = date(2026, 10, 12)
    # Two days before today are kept: the 10th and the 11th; the 9th goes.
    # It goes without being compressed first.
    assert tidy(tmp_path, today, max_days=2) == {"compressed": 2, "removed": 1}
    kept = sorted(path.name for path in tmp_path.rglob("*.qmev*"))
    assert kept == ["btcusd-2026-10-10.qmev.xz", "btcusd-2026-10-11.qmev.xz", "btcusd-2026-10-12.qmev"]
    assert (tmp_path / "bitstamp" / "btcusd" / "btcusd-2026-10-09.json").exists()
    assert tidy(tmp_path, today, max_days=2) == {"compressed": 0, "removed": 0}
