"""One recorded day through the market maker, as fast as it is written.

`DayReader` gives the new whole records of a day's file, open or compressed.
`DayRun` pushes them into the library's session (`quantmicrostructure.MakerSession`,
its ADR-017) and says what each finished minute looked like.

A minute is cut on the exchange's time, and closed by the first event of a later
one: what a minute says depends on the recording alone, not on when it was read.
A day followed live and the same day replayed the week after give the same rows.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, List, Optional

import numpy as np

from ..capture.events import HEADER, RECORD
from ..capture.files import EVENTS, PACKED, record_chunks, with_suffix

SECOND = 1_000_000_000
MINUTE = 60 * SECOND
DAY = 86_400 * SECOND

RECORDS = np.dtype([("ts", "<i8"), ("ts_recv", "<i8"), ("seq", "<u8"), ("order_id", "<u8"),
                    ("price", "<i8"), ("qty", "<i8"), ("type", "u1"), ("side", "u1")])
assert RECORDS.itemsize == RECORD.size
_BLOCK = RECORD.size * 65536


def midnight(day: date) -> int:
    """The start of a UTC day, in nanoseconds since the epoch."""
    return (day - date(1970, 1, 1)).days * DAY


def moment(ts: int) -> datetime:
    """Exact to the microsecond: a float of seconds is not."""
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=ts // 1000)


class DayReader:
    """The records of a day, those already there and those still to come. Opens
    the file read-only."""

    def __init__(self, stem: Path):
        self._stem = stem
        plain = with_suffix(stem, EVENTS)
        # Kept open: when the day is over the recorder compresses the file and
        # removes it, and what was not read yet is still there for this reader.
        self._stream = open(plain, "rb") if plain.exists() else None
        self._offset = HEADER.size

    def close(self) -> None:
        if self._stream is not None:
            self._stream.close()

    def new_records(self) -> Iterator[bytes]:
        """Blocks of whole records up to the end of the file as it is now. A day
        that is compressed is read once, in one go."""
        if self._stream is None:
            yield from record_chunks(with_suffix(self._stem, PACKED))
            return
        size = self._stream.seek(0, 2)
        if size < self._offset - HEADER.size:
            raise ValueError(f"{self._stem.name}: the file is shorter than what was read of it")
        while True:
            self._stream.seek(self._offset)
            block = self._stream.read(_BLOCK)
            block = block[:len(block) - len(block) % RECORD.size]
            # A power cut leaves zeros at the end, which the recorder removes when
            # it resumes: a sequence number is never 0.
            numbers = np.frombuffer(block, RECORDS)["seq"]
            if numbers.size and not numbers.all():
                block = block[:int(np.argmin(numbers != 0)) * RECORD.size]
            if not block:
                return
            self._offset += len(block)
            yield block


@dataclass(frozen=True)
class Minute:
    ts: int
    #: The session's snapshot at its end, in ticks and lots.
    state: dict


class DayRun:
    """A session over one UTC day."""

    def __init__(self, day: date, session):
        self.day = day
        self.session = session
        self.start = midnight(day)
        #: The next minute to close.
        self._open = self.start
        #: Fills before this one will not change any more.
        self._settled = 0

    @property
    def open_minute(self) -> int:
        """Start of the minute in progress: nothing after it has been closed."""
        return self._open

    def push(self, block: bytes) -> List[Minute]:
        """Whole records; the minutes they close."""
        closed: List[Minute] = []
        # The exchange's clock does not go back in a file; were it to, the event
        # would belong to the minute in progress.
        ts = np.maximum.accumulate(np.frombuffer(block, RECORDS)["ts"])
        done = 0
        while done < ts.size:
            boundary = self._open + MINUTE
            last = self._open >= self.start + DAY - MINUTE
            # What comes after midnight in the exchange's time but is in the file
            # of this day belongs to its last minute.
            upto = ts.size if last else int(np.searchsorted(ts, boundary, side="left"))
            if upto > done:
                self.session.push_records(block[done * RECORD.size:upto * RECORD.size])
                done = upto
            if done < ts.size:
                closed.append(self._close())
        return closed

    def finish(self) -> List[Minute]:
        """The day is over: closes what is left of it, silent minutes included."""
        self.session.finish()
        closed = []
        while self._open < self.start + DAY:
            closed.append(self._close())
        return closed

    def _close(self) -> Minute:
        minute = Minute(self._open, self.session.snapshot())
        self._open += MINUTE
        return minute

    def fills(self, longest: float) -> Optional[tuple]:
        """The fills that are new or may have changed since the last call, as the
        number of the first and the library's arrays; `longest` is the longest
        markout, in seconds."""
        first = self._settled
        fills = self.session.fills(since=first)
        if not len(fills["ts"]):
            return None
        final = fills["ts"] + int(longest * SECOND) < self.session.snapshot()["ts"]
        self._settled += int(np.argmin(final)) if not final.all() else len(final)
        return first, fills
