"""One event file per pair and per UTC day, and what goes with it (the
names are in `files.py`).

The event file is the source of truth (`quant-microstructure`, ADR-015). Each
one starts with a Clear and the whole book, so a day replays on its own, and
numbers its events from 1. A hole in the feed skips one number, then the
stream goes on with a Clear and a fresh book.

The sidecar says what the file cannot say in format version 1 (which kind of
stream, the tick and the lot) and how the day went: counts, time range, holes,
time without data (`outage.py`), defects. It is rewritten in place while the
day is open. A day without an event has a sidecar and no event file.

The checkpoints are the books the exchange published during the day, one JSON
line each, to check a replay against (`verify.py`).
"""

from __future__ import annotations

import gzip
import json
import logging
import os
import time
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import BinaryIO, Iterable, List, Optional

import numpy as np

from .bitstamp import Instrument, Snapshot
from .events import HEADER, RECORD, Event, EventType, write_header
from .files import CHECKPOINTS, EVENTS, SIDECAR, day_of, day_stem, stem_of, with_suffix
from .outage import RECORDS, Outage

logger = logging.getLogger("data_ingest.capture")

#: A pair last recorded longer ago than this, in days, is one that was given
#: up and is taken up again: the days in between are not an outage.
LONGEST_OUTAGE = 31

#: A file loses what was being written by whole blocks of this size.
BLOCK = 4096


def settle(root: Path, instrument: Instrument, today: date) -> List[Path]:
    """Writes the sidecars that the days before `today` lack, `today` being
    the day the recorder is at: it has done with the others. A day that cannot
    be settled keeps the sidecar it has; the event files of these are returned."""
    failed = []
    for day in unsettled_days(root, instrument, today):
        try:
            writer = DayWriter(root, instrument, day)
            writer.outage.follow(writer.read_earlier())
            writer.close(closed=True)
        except Exception as exc:
            logger.warning("%s: the sidecar of %s cannot be completed: %s", instrument.pair, day, exc)
            failed.append(with_suffix(day_stem(root, instrument.venue, instrument.pair, day), EVENTS))
    return failed


def unsettled_days(root: Path, instrument: Instrument, today: date) -> List[date]:
    """The days before `today` whose sidecar does not say how they ended,
    because the recording stopped in them for good, and those between two
    recorded days that have no sidecar: nobody recorded them."""
    folder = day_stem(root, instrument.venue, instrument.pair, today).parent
    sidecars = {day_of(stem_of(path)): path for path in folder.glob(f"{instrument.pair}-????-??-??{SIDECAR}")}
    found = sorted(day for day in sidecars if day < today)
    days = [day for day in found if _left_open(sidecars[day])]
    for day, following in zip(found, found[1:] + [today]):
        if (following - day).days <= LONGEST_OUTAGE:
            days += [day + timedelta(days=n) for n in range(1, (following - day).days)]
    return sorted(days)


def _left_open(path: Path) -> bool:
    """Whether the day of a sidecar is still to be closed. One whose events
    were compressed or removed is not: they cannot be resumed. One that says
    closed is, when its file does not hold the events it counts: a power cut
    soon after midnight can keep the sidecar and lose the end of the events
    (#126), and compressing them would keep the zeros for good."""
    sidecar = _read_json(path)
    events = with_suffix(stem_of(path), EVENTS)
    if not events.exists():
        return not sidecar.get("closed") and sidecar.get("events") == 0
    try:
        return not sidecar.get("closed") or numbered_records(events) != sidecar.get("events")
    except OSError:
        return True  # `settle` meets the same error, says it, and the day waits


def _read_json(path: Path) -> dict:
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def numbered_records(path: Path) -> int:
    """How many records of an event file to go on from: the whole ones, without
    those at its end whose sequence number is 0. Numbers start at 1: a power cut
    can leave zeros where the last events were being written (#126). The zeros
    can start inside the last record, at a block's edge: it goes too."""
    left = max(path.stat().st_size - HEADER.size, 0) // RECORD.size
    with open(path, "rb") as events:
        while left:
            block = min(left, 65536)
            events.seek(HEADER.size + (left - block) * RECORD.size)
            numbered = np.flatnonzero(np.frombuffer(events.read(block * RECORD.size), RECORDS)["seq"])
            if len(numbered):
                whole = left - block + int(numbered[-1]) + 1
                start = HEADER.size + (whole - 1) * RECORD.size
                events.seek(start)
                last, after = events.read(RECORD.size), events.read(RECORD.size)
                edge = -start % BLOCK
                torn = after and not any(after) and 0 < edge < RECORD.size and not any(last[edge:])
                return whole - 1 if torn else whole
            left -= block
    return 0


class DayWriter:
    """Appends to the files of one day. Reopening a day that already has a
    file resumes it: a record cut short by a crash is dropped, so are the zeros
    a power cut left at the end, and numbering goes on from the last event. The
    time without data of what the file held is then unknown, until `outage` is
    made to follow `read_earlier`. The event file is created by the first
    event."""

    def __init__(self, root: Path, instrument: Instrument, day: date):
        self.instrument = instrument
        self.day = day
        stem = day_stem(root, instrument.venue, instrument.pair, day)
        stem.parent.mkdir(parents=True, exist_ok=True)
        self.path = with_suffix(stem, EVENTS)
        self.sidecar_path = with_suffix(stem, SIDECAR)
        self.checkpoints_path = with_suffix(stem, CHECKPOINTS)

        #: How the day went: holes, reconnections, defects, checkpoints.
        self.quality: Counter = Counter()
        self.seq = 0
        self.events = 0
        self.first_ts_recv: Optional[int] = None
        self.last_ts_recv: Optional[int] = None
        self.outage = Outage(day)
        self._earlier = 0  # the records the file held when it was resumed
        self._file: Optional[BinaryIO] = None

        self.quality.update(_read_json(self.sidecar_path).get("quality", {}))
        size = self.path.stat().st_size if self.path.exists() else 0
        if size >= HEADER.size:
            whole = numbered_records(self.path)
            dropped = (size - HEADER.size) // RECORD.size - whole
            if dropped:
                logger.warning("%s: dropped %d records at the end, zeros left by a power cut", self.path.name, dropped)
            # Without an event the header goes too, and is written again: it may be zeros as well.
            os.truncate(self.path, HEADER.size + whole * RECORD.size if whole else 0)
            self._open()
            self.events = whole
            if whole:
                with open(self.path, "rb") as tail:
                    tail.seek(HEADER.size + (whole - 1) * RECORD.size)
                    last = RECORD.unpack(tail.read(RECORD.size))
                    self.seq, self.last_ts_recv = last[2], last[1]
                    tail.seek(HEADER.size)
                    self.first_ts_recv = RECORD.unpack(tail.read(RECORD.size))[1]
            self._earlier = whole
            self.outage.complete = whole == 0

    def read_earlier(self) -> Outage:
        """Goes over the events the file held when it was resumed. It only
        reads, up to where this writer started: a thread can do it while events
        are appended. The events and not the sidecar, which is older than a
        crash and may describe events a power cut took back. The header is not
        checked: a damaged one did not keep the day from being resumed."""
        earlier = Outage(self.day)
        if not self._earlier:
            return earlier
        with open(self.path, "rb") as events:
            events.seek(HEADER.size)
            left = self._earlier
            while left:
                chunk = events.read(RECORD.size * min(left, 65536))
                left -= len(chunk) // RECORD.size
                if len(chunk) % RECORD.size or not chunk:
                    raise ValueError(f"{self.path}: shorter than when it was resumed")
                earlier.replay([chunk])
        return earlier

    def _open(self) -> BinaryIO:
        self._file = open(self.path, "ab")
        if self._file.tell() < HEADER.size:
            self._file.truncate(0)
            write_header(self._file)
        return self._file

    def write(self, events: Iterable[Event]) -> None:
        """Appends events, numbering them (their own `seq` is ignored)."""
        write = (self._file or self._open()).write
        for event in events:
            self.seq += 1
            write(RECORD.pack(event.ts, event.ts_recv, self.seq, event.order_id, event.price, event.qty,
                              event.type, event.side))
            self.events += 1
            if self.first_ts_recv is None:
                self.first_ts_recv = event.ts_recv
            self.last_ts_recv = event.ts_recv
            self.outage.event(event.ts, event.type is EventType.CLEAR)

    def gap(self) -> None:
        """Marks a hole: the next event skips a number. Nothing to mark in a
        file that is still empty."""
        if self.events:
            self.seq += 1
            self.quality["gaps"] += 1

    def checkpoint(self, snapshot: Snapshot) -> None:
        line = json.dumps({"time_us": snapshot.time_us, "orders": snapshot.orders}, separators=(",", ":"))
        # One gzip member per checkpoint: the file stays readable while it grows.
        with open(self.checkpoints_path, "ab") as out:
            out.write(gzip.compress(line.encode() + b"\n"))

    def flush(self) -> None:
        if self._file is not None:
            self._file.flush()

    def save(self, closed: bool = False, now: Optional[int] = None) -> None:
        """Flushes the events and rewrites the sidecar, as of `now` (the
        clock's time by default). A day that is closed is counted to its end."""
        self.flush()
        sidecar = {
            "format": "QMEV",
            "version": 1,
            "kind": "l3",
            "venue": self.instrument.venue,
            "pair": self.instrument.pair,
            "day": self.day.isoformat(),
            "tick_size": self.instrument.tick_size,
            "lot_size": self.instrument.lot_size,
            "price_decimals": self.instrument.price_decimals,
            "qty_decimals": self.instrument.qty_decimals,
            "events": self.events,
            "last_seq": self.seq,
            "first_ts_recv": self.first_ts_recv,
            "last_ts_recv": self.last_ts_recv,
            **self.outage.describe(self.outage.end if closed else time.time_ns() if now is None else now),
            "closed": closed,
            "quality": dict(sorted(self.quality.items())),
        }
        temporary = self.sidecar_path.with_name(self.sidecar_path.name + ".tmp")
        temporary.write_text(json.dumps(sidecar, indent=2) + "\n")
        os.replace(temporary, self.sidecar_path)

    def close(self, closed: bool = False, now: Optional[int] = None) -> None:
        """`closed` when the day is over. The sidecar only says so if the whole
        file was counted: `settle` comes back to it otherwise."""
        self.save(closed and self.outage.complete, now)
        if self._file is not None:
            self._file.close()
            self._file = None
