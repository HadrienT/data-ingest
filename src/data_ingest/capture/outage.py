"""How much of a day its recording says nothing about: `seconds_without_data`.

The book of a recorded day is known from a Clear, which starts it, for as long
as events follow one another. Every Clear after the first comes after a hole:
the feed was cut or a message lost, the book was not to be trusted any more, or
nobody was recording (`service.py`, `writer.py`). So, of the 24 hours of a UTC
day, these are without data:

- from midnight to the first book, unless the file starts with the book of the
  day before, carried over midnight;
- from the last event before a Clear to that Clear, whatever cut the
  recording: a dropped connection, a snapshot refused for hours, a service or
  a server that was off;
- from the last event to the end of the day, or to now while it is not over.

There is no threshold: a hole of three seconds counts three seconds. A stretch
without any event and without a hole counts nothing: every message names the
one before it, so none was missed, and the book did not move.

The clock is the exchange's (`ts`), not the receiver's: a recorder that runs
late, on a machine short of memory for instance, writes at 00:01 what the
exchange said at 23:54, and the minutes in between are not in the file of the
day. In the middle of a day this is the time `quant-microstructure` calls
unknown (`calibration/day_reducer.hpp`), but for some milliseconds a hole: it
waits for the first event after the fresh book. The two ends of the day are
added here.

A sidecar holds the count up to a time, `counted_to`: its end for a day that is
over, the last save for the day being recorded. The recorder saves every 15
seconds, so a sidecar older than `STALE` is one nobody writes any more, and the
time since then is without data too: `seconds_without_data` adds it.

The count never stands in the way of the recording: what an earlier run left in
the file is gone over beside it (`service.py`). Until that is done, or if the
file cannot be read, the count is unknown (None), not zero, like that of a
sidecar written before the count existed. `ingest capture-verify` computes it
from the events.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Iterable, List, Optional

import numpy as np

from .events import EventType

SECOND = 1_000_000_000
DAY = 86_400 * SECOND
#: A sidecar this old is not being written any more (nanoseconds).
STALE = 60 * SECOND

#: The records of an event file, as numpy reads them (`events.RECORD`).
_RECORDS = np.dtype([("ts", "<i8"), ("ts_recv", "<i8"), ("seq", "<u8"), ("order_id", "<u8"),
                     ("price", "<i8"), ("qty", "<i8"), ("type", "u1"), ("side", "u1")])


def day_start(day: date) -> int:
    """Midnight UTC at the start of `day`, in nanoseconds since the epoch."""
    return (day - date(1970, 1, 1)).days * DAY


class Outage:
    """Counts the time without data of one day, event after event."""

    def __init__(self, day: date):
        self.start = day_start(day)
        self.end = self.start + DAY
        #: Every book of the day, in the order of the file: the time it starts
        #: at and the latest time it is known at. They can be the day before's:
        #: a file starts with the book it inherits.
        self.books: List[List[int]] = []
        #: False while events that are in the file were not gone over: the
        #: count is then unknown.
        self.complete = True

    def event(self, ts: int, clear: bool) -> None:
        if clear:
            self.books.append([ts, ts])
        elif not self.books:
            self.books.append([self.start, ts])
        elif ts > self.books[-1][1]:
            self.books[-1][1] = ts

    def replay(self, chunks: Iterable[bytes]) -> None:
        """The same over blocks of whole records (`files.record_chunks`),
        fast enough to go over the whole day when the recording resumes: about
        a second for 1.7 GB in the page cache."""
        for chunk in chunks:
            records = np.frombuffer(chunk, _RECORDS)
            done = 0
            for clear in np.flatnonzero(records["type"] == EventType.CLEAR):
                # Between two Clears only the latest time matters.
                if clear > done:
                    self.event(int(records["ts"][done:clear].max()), False)
                self.event(int(records["ts"][clear]), True)
                done = clear + 1
            if done < len(records):
                self.event(int(records["ts"][done:].max()), False)

    def follow(self, earlier: "Outage") -> None:
        """Puts before the events of this one those of `earlier`, which the
        same file holds before them."""
        self.books[:0] = earlier.books
        self.complete = True

    @property
    def last_ts(self) -> Optional[int]:
        """Exchange time of the latest event, None before the first one."""
        return max((last for _, last in self.books), default=None)

    def until(self, now: int) -> int:
        """Nanoseconds without data from the start of the day to `now`, or to
        its end when it is over."""
        lost, known_to = 0, self.start
        for first, last in self.books:
            lost += max(0, min(first, self.end) - known_to)
            known_to = max(known_to, last)
        return lost + max(0, min(now, self.end) - known_to)

    def describe(self, now: int) -> dict:
        """The entries of the sidecar, at `now`."""
        counted_to = min(max(now, self.start), self.end)
        return {
            "last_ts": self.last_ts,
            "seconds_without_data": self.until(counted_to) / SECOND if self.complete else None,
            "counted_to": counted_to,
        }


def seconds_without_data(sidecar: dict, now: datetime) -> Optional[float]:
    """The count of a sidecar as of `now`, None when it has none."""
    counted = sidecar.get("seconds_without_data")
    if counted is None:
        return None
    at = int(now.timestamp() * SECOND)
    counted_to = sidecar["counted_to"]
    if at - counted_to <= STALE:
        return counted
    end = day_start(date.fromisoformat(sidecar["day"])) + DAY
    return counted + (min(at, end) - counted_to) / SECOND
