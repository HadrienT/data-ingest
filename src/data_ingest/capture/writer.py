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
import os
import time
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import BinaryIO, Iterable, List, Optional

from .bitstamp import Instrument, Snapshot
from .events import HEADER, RECORD, Event, EventType, write_header
from .files import CHECKPOINTS, EVENTS, SIDECAR, day_of, day_stem, record_chunks, stem_of, with_suffix
from .outage import Outage

#: A pair last recorded longer ago than this, in days, is one that was given
#: up and is taken up again: the days in between are not an outage.
LONGEST_OUTAGE = 31


def unsettled_days(root: Path, instrument: Instrument, today: date) -> List[date]:
    """The days before `today` whose sidecar does not say how they ended: the
    last one recorded, when the recording stopped in it for good, and those
    after it, which nobody recorded."""
    folder = day_stem(root, instrument.venue, instrument.pair, today).parent
    sidecars = sorted(folder.glob(f"{instrument.pair}-????-??-??{SIDECAR}"))
    if not sidecars:
        return []
    stem = stem_of(sidecars[-1])
    sidecar = _read_json(sidecars[-1])
    first = day_of(stem)
    # Compressed or removed: whoever did it closed the day, its events cannot be resumed.
    if sidecar.get("closed") or not (with_suffix(stem, EVENTS).exists() or sidecar.get("events") == 0):
        first += timedelta(days=1)
    days = (today - first).days
    return [first + timedelta(days=n) for n in range(days)] if days <= LONGEST_OUTAGE else []


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


class DayWriter:
    """Appends to the files of one day. Reopening a day that already has a
    file resumes it: a record cut short by a crash is dropped and numbering
    goes on from the last one. The event file is created by the first event."""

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
        self._file: Optional[BinaryIO] = None

        size = self.path.stat().st_size if self.path.exists() else 0
        if size >= HEADER.size:
            previous = _read_json(self.sidecar_path)
            self._file = open(self.path, "ab")
            whole = (size - HEADER.size) // RECORD.size
            self._file.truncate(HEADER.size + whole * RECORD.size)
            self.events = whole
            if whole:
                with open(self.path, "rb") as tail:
                    tail.seek(HEADER.size + (whole - 1) * RECORD.size)
                    last = RECORD.unpack(tail.read(RECORD.size))
                    self.seq, self.last_ts_recv = last[2], last[1]
                    tail.seek(HEADER.size)
                    self.first_ts_recv = RECORD.unpack(tail.read(RECORD.size))[1]
            self.quality.update(previous.get("quality", {}))
            self._resume_outage(previous)

    def _resume_outage(self, previous: dict) -> None:
        """The time without data goes on from the sidecar, plus the events
        written after it was. A sidecar without the count, or that describes
        other events than those of the file (a power cut took them), is of no
        use: the whole file is read again."""
        counted = previous.get("events", 0)
        if "seconds_without_data" in previous and self._seq_of(counted - 1) == previous["last_seq"]:
            self.outage.resume(previous)
        else:
            counted = 0
        self.outage.replay(record_chunks(self.path, skip=counted))

    def _seq_of(self, index: int) -> Optional[int]:
        """The number of an event of the file, None when it holds no such event."""
        if not 0 <= index < self.events:
            return None
        with open(self.path, "rb") as stream:
            stream.seek(HEADER.size + index * RECORD.size)
            return RECORD.unpack(stream.read(RECORD.size))[2]

    def _create(self) -> BinaryIO:
        self._file = open(self.path, "wb")
        write_header(self._file)
        return self._file

    def write(self, events: Iterable[Event]) -> None:
        """Appends events, numbering them (their own `seq` is ignored)."""
        write = (self._file or self._create()).write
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
        self.save(closed, now)
        if self._file is not None:
            self._file.close()
