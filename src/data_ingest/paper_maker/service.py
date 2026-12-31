"""The paper market maker, running on the book being recorded.

    ingest paper-maker            until stopped

No account and no order: the quotes of `quant-microstructure`'s market maker are
matched against the recorded stream, as in its backtest, and nobody reacts to them.

It is a reader of the capture's files (`capture/files.py`), in a process of its own,
and only that: it opens them read-only, so stopping it, or its failing, changes
nothing to the recording. Every second it reads what is new; every minute it writes
(`tables.py`).

**Restart.** The state is never saved. The day is replayed from its start (some
20 s for a full one) and gives the same fills, because everything that decides
them is either in the file or in `paper_maker_parameters`.

**Parameters.** Day D quotes with the calibration of D-1, which
`microstructure-calibration` writes at about 01:20 UTC. Until then it uses that of
D-2. Nothing older: with neither, it stops quoting and says why. A newer
calibration found during the day takes effect at the next minute, once that is
written down.

**Midnight UTC.** Each day starts flat. What is held at the end of a day is valued
at the last mid of that day, with no cost to close it: a convention, so that a day
can be replayed on its own.

**Days missed.** At the start, every day whose events are still on the disk and
that has no last minute is run first, the oldest first. They use the calibration of
the day before from midnight on, where a day followed live waits for it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd

from ..capture.bitstamp import VENUE
from ..capture.files import EVENTS, PACKED, SIDECAR, day_of, day_stem, stem_of, with_suffix
from ..capture.health import feed_health
from ..core.database import Database
from ..core.health import health_server
from ..sources.microstructure_calibration import WHOLE_DAY, MicrostructureCalibration
from . import tables
from .day import DAY, MINUTE, DayReader, DayRun, Minute, midnight, moment

logger = logging.getLogger("data_ingest.paper_maker")

POLL_SECONDS = 1.0
#: A day may quote with the calibration of the day before, or the one before that.
OLDEST_CALIBRATION = 2
#: Without a new row for this long while the feed is alive, the page says 503.
LATE = timedelta(minutes=3)
#: A day that is over and fails this many times in a row is left out until the
#: next start: one unreadable file must not stop the days after it.
MOST_TRIES = 3
CHECKS = ("rows",)
CALIBRATION = MicrostructureCalibration.table


def utc_today() -> date:
    return datetime.now(timezone.utc).date()


def config_id(settings: dict) -> str:
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()[:12]


class Store:
    """The four tables."""

    def __init__(self, db: Database):
        self.db = db

    def prepare(self) -> None:
        for table in tables.ALL:
            self.db.ensure_table(table)

    def write(self, table, rows: List[tuple]) -> None:
        if rows:
            # dtype=object: None stays None, integers stay integers.
            self.db.write(table, pd.DataFrame(rows, columns=table.column_names, dtype=object))

    def add_config(self, row: tuple) -> None:
        """Keeps the first row of an id: `first_seen` does not move."""
        marks = ", ".join(["%s"] * len(row))
        with self.db.connect() as conn:
            conn.execute(f"INSERT INTO {tables.CONFIG.qualified} VALUES ({marks}) ON CONFLICT DO NOTHING", row)

    def finished(self, pair: str, config: str) -> set:
        """The days that have their last minute."""
        with self.db.connect() as conn:
            return {day for (day,) in conn.execute(
                f"SELECT date FROM {tables.MINUTES.qualified} WHERE venue = %s AND pair = %s AND config_id = %s "
                "AND ts = (date + time '23:59') AT TIME ZONE 'UTC'", (VENUE, pair, config))}

    def clear(self, pair: str, day: date, config: str) -> None:
        """Before a day is written again from its start."""
        with self.db.connect() as conn:
            for table in (tables.MINUTES, tables.FILLS):
                conn.execute(f"DELETE FROM {table.qualified} WHERE venue = %s AND pair = %s AND date = %s "
                             "AND config_id = %s", (VENUE, pair, day, config))

    def parameters(self, pair: str, day: date, config: str) -> List[tuple]:
        with self.db.connect() as conn:
            return conn.execute(
                "SELECT since, quoting, reason, calibration_date, sigma, k, a "
                f"FROM {tables.PARAMETERS.qualified} WHERE venue = %s AND pair = %s AND date = %s "
                "AND config_id = %s ORDER BY since", (VENUE, pair, day, config)).fetchall()

    def calibration(self, pair: str, day: date) -> Tuple[Optional[date], Dict[str, float]]:
        """The latest calibration usable on `day`, and its values for the day."""
        with self.db.connect() as conn:
            if conn.execute("SELECT to_regclass(%s)", (CALIBRATION.qualified,)).fetchone()[0] is None:
                return None, {}
            rows = conn.execute(
                f"SELECT date, parameter, value FROM {CALIBRATION.qualified} "
                "WHERE venue = %s AND pair = %s AND hour = %s AND date >= %s AND date < %s",
                (VENUE, pair, WHOLE_DAY, day - timedelta(days=OLDEST_CALIBRATION), day)).fetchall()
        if not rows:
            return None, {}
        latest = max(row[0] for row in rows)
        return latest, {name: value for found, name, value in rows if found == latest}


class PaperMaker:
    """The market maker over the days of one pair, one after the other."""

    def __init__(self, root: Path, pair: str, store: Store):
        # Only this service's image has the library (Dockerfile.paper-maker).
        import quantmicrostructure
        from quantmicrostructure import market_maker

        self.library = market_maker
        self.sha = quantmicrostructure.build_info()["git_sha"]
        self.root, self.pair, self.store = root, pair, store
        self.settings = market_maker.Settings()
        described = self.settings.as_dict() | {"sigma_parameter": market_maker.SIGMA}
        self.config = config_id(described)
        self._config_row = (self.config, *(described[c] for c in tables.CONFIG.column_names[1:-1]),
                            datetime.now(timezone.utc))
        self.run: Optional[DayRun] = None
        self.reader: Optional[DayReader] = None
        self.tick = self.lot = 0.0
        self._in_use: Optional[date] = None
        self._asked = 0.0
        self._minutes: List[Minute] = []
        self._fresh = True
        self._failed: Dict[date, int] = {}
        #: End of the last minute written.
        self.written: Optional[datetime] = None

    # ------------------------------------------------------------------ days

    def prepare(self) -> None:
        self.store.prepare()
        self.store.add_config(self._config_row)

    def days(self) -> List[date]:
        """The recorded days whose events are still there."""
        folder = self.root / VENUE / self.pair
        return sorted({day_of(stem_of(path)) for suffix in (EVENTS, PACKED)
                       for path in folder.glob(f"{self.pair}-????-??-??{suffix}")})

    def open(self, day: date) -> None:
        stem = day_stem(self.root, VENUE, self.pair, day)
        sidecar = json.loads(with_suffix(stem, SIDECAR).read_text())
        self.tick, self.lot = 10.0 ** -sidecar["price_decimals"], 10.0 ** -sidecar["qty_decimals"]
        self.run = DayRun(day, self.library.open_session(self.settings, self.lot))
        self._minutes, self._fresh = [], True
        self._choose_parameters(day)
        self.reader = DayReader(stem)
        logger.info("%s: running, parameters of %s", day, self._in_use or "no day: not quoting")

    def close(self) -> None:
        if self.reader is not None:
            self.reader.close()
        self.reader = self.run = None

    # ------------------------------------------------------------ parameters

    def _choose_parameters(self, day: date) -> None:
        """Those this day already used, at the times it used them, or a first
        choice, written before it is used."""
        used = self.store.parameters(self.pair, day, self.config)
        self._in_use = None
        if not used:
            self._change(midnight(day), *self.store.calibration(self.pair, day))
            return
        for since, quoting, _, calibrated, sigma, k, a in used:
            # From the datetime's integers: a float would lose the nanoseconds.
            at = (since - moment(0)) // timedelta(microseconds=1) * 1000
            self._schedule(at, calibrated, {"sigma": sigma, "k": k, "A": a} if quoting else None)

    def _change(self, at: int, calibrated: Optional[date], values: Dict[str, float]) -> None:
        reason, found = None, None
        if calibrated is None:
            reason = f"no calibration of the {OLDEST_CALIBRATION} days before"
        else:
            try:
                found = self.library.quoting_parameters(values, self.settings.gamma)
            except ValueError as exc:
                reason = f"{calibrated}: {exc}"
        if reason:
            logger.warning("%s: not quoting: %s", self.run.day, reason)
        quoted = tuple(found[name] for name in ("sigma", "k", "A")) if found else (None, None, None)
        self.store.write(tables.PARAMETERS, [(VENUE, self.pair, self.run.day, self.config, moment(at),
                                              found is not None, reason, calibrated, *quoted, self.sha)])
        self._schedule(at, calibrated, found)

    def _schedule(self, at: int, calibrated: Optional[date], found: Optional[dict]) -> None:
        if found is None:
            self.run.session.stop(at)
        else:
            self.run.session.schedule(at, **{**found, "gamma": self.settings.gamma})
        self._in_use = calibrated

    def _look_for_newer(self) -> None:
        """Once a minute, until the calibration of the day before is there."""
        if self._in_use == self.run.day - timedelta(days=1) or time.monotonic() - self._asked < 60:
            return
        self._asked = time.monotonic()
        calibrated, values = self.store.calibration(self.pair, self.run.day)
        if calibrated is not None and (self._in_use is None or calibrated > self._in_use):
            # The first minute of which nothing was read yet.
            at = max(self.run.open_minute, self.run.session.snapshot()["ts"] // MINUTE * MINUTE) + MINUTE
            if at < self.run.start + DAY:
                logger.info("%s: parameters of %s from %s", self.run.day, calibrated, moment(at))
                self._change(at, calibrated, values)

    # ------------------------------------------------------------------ rows

    def _row(self, minute: Minute) -> tuple:
        state = self.library.in_units(minute.state, self.tick, self.lot)
        columns = tables.MINUTES.column_names[5:-1]
        return (VENUE, self.pair, self.run.day, self.config, moment(minute.ts), *(state[c] for c in columns), self.sha)

    def _fill_rows(self) -> List[tuple]:
        found = self.run.fills(max(self.library.HORIZONS))
        if found is None:
            return []
        first, fills = found

        def known(ticks: float) -> Optional[float]:
            return float(ticks) * self.tick if ticks == ticks else None

        return [
            (VENUE, self.pair, self.run.day, self.config, first + i, moment(int(fills["ts"][i])),
             "buy" if fills["sign"][i] > 0 else "sell", float(fills["price"][i]) * self.tick,
             float(fills["qty"][i]) * self.lot, bool(fills["maker"][i]), known(fills["mid_before"][i]),
             *(known(markout[i]) for markout in fills["markouts"]), self.sha)
            for i in range(len(fills["ts"]))
        ]

    def write(self) -> None:
        """What was closed since the last time. If the database refuses, the day
        is run again from its start (`follow`): nothing is lost."""
        if not self._minutes:
            return
        rows = [self._row(minute) for minute in self._minutes]
        fills = self._fill_rows()
        if self._fresh:
            # Another version of the library may have found more fills.
            self.store.clear(self.pair, self.run.day, self.config)
            self._fresh = False
        # The fills first: a day with its last minute is complete.
        self.store.write(tables.FILLS, fills)
        self.store.write(tables.MINUTES, rows)
        self.written = moment(self._minutes[-1].ts + MINUTE)
        self._minutes = []

    # ------------------------------------------------------------------ loop

    def read(self) -> None:
        for block in self.reader.new_records():
            self._minutes += self.run.push(block)

    def step(self, over: bool) -> bool:
        """Reads what is new and writes the minutes it closed. `over`: the day is
        complete on the disk, and was before this call. True when it is done."""
        self._look_for_newer()
        self.read()
        if over:
            self._minutes += self.run.finish()
        self.write()
        return over

    def follow(self, stop: threading.Event) -> None:
        """Until stopped."""
        self.prepare()
        waiting = 1.0
        while not stop.is_set():
            try:
                self._follow_days(stop)
                waiting = 1.0
            except Exception:
                # The database, or a file that changed under the reader.
                if self.run is not None:
                    self._failed[self.run.day] = self._failed.get(self.run.day, 0) + 1
                logger.exception("Stopped, starting the day again in %.0f s", waiting)
                stop.wait(waiting)
                waiting = min(2 * waiting, 60.0)
            finally:
                self.close()

    def _follow_days(self, stop: threading.Event) -> None:
        done = self.store.finished(self.pair, self.config)
        while not stop.is_set():
            days = self.days()
            left = [day for day in days if day not in done
                    and (day == days[-1] or self._failed.get(day, 0) < MOST_TRIES)]
            if not left:
                stop.wait(POLL_SECONDS)
                continue
            day = left[0]
            self.open(day)
            finished = False
            while not finished and not stop.is_set():
                # The recorder closes a day before it opens the next one.
                over = any(other > day for other in self.days())
                finished = self.step(over)
                if not finished:
                    stop.wait(POLL_SECONDS)
            self.close()
            if finished:
                logger.info("%s: complete", day)
                done.add(day)
                self._failed.pop(day, None)

    # ---------------------------------------------------------------- health

    def health(self, now: datetime) -> Dict[str, Tuple[bool, str]]:
        if self.written is None:
            return {"rows": (False, "no minute written yet")}
        said = f"last minute written ends {self.written:%Y-%m-%d %H:%M} UTC"
        if now - self.written <= LATE:
            return {"rows": (True, said)}
        alive, feed = feed_health(self.root, self.pair, now)
        return {"rows": (not alive, f"{said}; {feed}")}


def run(root: Path, pair: str, db: Database, port: int, stop: threading.Event) -> None:
    maker = PaperMaker(root, pair, Store(db))
    logger.info("Paper market maker on %s, configuration %s, library %s", pair, maker.config, maker.sha)
    if port:
        server = health_server(CHECKS, maker.health, port)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    maker.follow(stop)
