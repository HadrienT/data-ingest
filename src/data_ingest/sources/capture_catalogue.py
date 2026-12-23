"""The catalogue of what the capture service recorded: one row per pair and
per day, with its time range, its size and how the day went.

The files are the source of truth and the database only describes them
(`quant-microstructure`, ADR-015): this source reads the sidecar the capture
writes next to each day file (`capture/writer.py`) and never the other way
round. The capture itself does not touch Postgres, so it keeps recording when
the database is down; this run catches up afterwards.

`price_decimals` and `qty_decimals` turn the integers of a file into prices
and sizes: a price of 8340709 with two decimals is 83407.09. `gaps` is the
number of holes in the numbering of the file, each followed by a Clear and a
fresh book; `checkpoints_failed` the number of times the recorded book was
not the one the exchange published.

`seconds_without_data` is how long of the 86,400 seconds of the day the
recording says nothing about, whatever the reason, the recorder being off
included (`capture/outage.py`): up to the end of the day once it is over, up
to now for the day being recorded, a silence still going on included. NULL
when it is not known: a day recorded before 23 December 2026, when the count
was added, until `ingest capture-verify --save` has computed it.

`path` is relative to `CAPTURE_DIR` and names the events as they are now: a
plain file while the day is open, a compressed one afterwards (`bytes` is the
size of that file, `events` times 50 plus 8 the size once decompressed), and
NULL once the day was removed to make room. Its row stays, like the bars
computed from it. Every sidecar is read at every run: what changes a row
(compression, removal) does not touch the sidecar, and there is one small file
per pair and per day.

The run fails, after writing, when a pair of `CAPTURE_PAIRS` has recorded
nothing for some minutes (`capture/health.py`): Airflow then shows it even where
nothing probes the service.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterator, List, Optional

import pandas as pd
from psycopg import Connection, sql

from ..capture.files import EVENTS, events_file, stem_of
from ..capture.health import feed_health
from ..capture.outage import seconds_without_data
from ..config import CAPTURE_DIR, CAPTURE_PAIRS
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.capture_catalogue")


class CaptureSilent(RuntimeError):
    """A pair has recorded nothing for too long."""


def _time(nanoseconds: Optional[int]) -> Optional[datetime]:
    if nanoseconds is None:
        return None
    return datetime.fromtimestamp(nanoseconds / 1e9, tz=timezone.utc)


def catalogue_row(sidecar: dict, events_path: Optional[Path], root: Path, now: datetime) -> tuple:
    """One row of the table as of `now`, from one sidecar and the events it
    describes (None when they were removed, or when there are none yet)."""
    quality = sidecar.get("quality", {})
    count = quality.get("latency_count", 0)
    return (
        sidecar["venue"],
        sidecar["pair"],
        date.fromisoformat(sidecar["day"]),
        str(events_path.relative_to(root)) if events_path else None,
        sidecar["kind"],
        sidecar["price_decimals"],
        sidecar["qty_decimals"],
        events_path.stat().st_size if events_path else None,
        sidecar["events"],
        _time(sidecar.get("first_ts_recv")),
        _time(sidecar.get("last_ts_recv")),
        quality.get("gaps", 0),
        quality.get("disconnections", 0),
        quality.get("chain_breaks", 0),
        quality.get("checkpoints_ok", 0),
        quality.get("checkpoints_failed", 0),
        quality.get("crossed_book", 0),
        quality.get("unknown_order", 0) + quality.get("duplicate_order", 0) + quality.get("empty_order", 0),
        quality["latency_ns_sum"] / count / 1e6 if count else None,
        quality["latency_ns_max"] / 1e6 if count else None,
        # A day left open by a crash was closed by whoever compressed or removed it.
        bool(sidecar.get("closed")) or (sidecar["events"] > 0 and (events_path is None or not events_path.name.endswith(EVENTS))),
        seconds_without_data(sidecar, now),
    )


def scan(root: Path, now: Optional[datetime] = None) -> List[tuple]:
    now = now or datetime.now(timezone.utc)
    rows = []
    for path in sorted(root.glob("*/*/*.json")):
        try:
            sidecar = json.loads(path.read_text())
            rows.append(catalogue_row(sidecar, events_file(stem_of(path)), root, now))
        except (OSError, ValueError, KeyError) as exc:
            # Read while the capture was replacing or compressing it, or not a sidecar.
            logger.warning("Skipping %s: %s", path, exc)
    return rows


class CaptureCatalogue(Source):
    name = "capture-catalogue"
    description = "Catalogue of the recorded order book files: time range, size, holes, checks"
    write_mode = WriteMode.UPSERT
    schedule = "*/15 * * * *"

    table = TableSpec(
        schema="microstructure",
        name="capture_files",
        columns=(
            Column("venue", "TEXT", nullable=False),
            Column("pair", "TEXT", nullable=False),
            Column("date", "DATE", nullable=False),
            Column("path", "TEXT"),
            Column("kind", "TEXT", nullable=False),
            Column("price_decimals", "INTEGER", nullable=False),
            Column("qty_decimals", "INTEGER", nullable=False),
            Column("bytes", "BIGINT"),
            Column("events", "BIGINT", nullable=False),
            Column("first_ts_recv", "TIMESTAMPTZ"),
            Column("last_ts_recv", "TIMESTAMPTZ"),
            Column("gaps", "BIGINT", nullable=False),
            Column("disconnections", "BIGINT", nullable=False),
            Column("chain_breaks", "BIGINT", nullable=False),
            Column("checkpoints_ok", "BIGINT", nullable=False),
            Column("checkpoints_failed", "BIGINT", nullable=False),
            Column("crossed_book", "BIGINT", nullable=False),
            Column("defects", "BIGINT", nullable=False),
            Column("latency_ms_mean", "DOUBLE PRECISION"),
            Column("latency_ms_max", "DOUBLE PRECISION"),
            Column("closed", "BOOLEAN", nullable=False),
            Column("seconds_without_data", "DOUBLE PRECISION"),
        ),
        primary_key=("venue", "pair", "date"),
        indexes=(("date",),),
    )

    def ensure_companions(self, conn: Connection) -> None:
        """Adds the column a table created before it lacks."""
        conn.execute(
            sql.SQL("ALTER TABLE {}.{} ADD COLUMN IF NOT EXISTS seconds_without_data DOUBLE PRECISION").format(
                sql.Identifier(self.table.schema), sql.Identifier(self.table.name)))

    def fetch(self, window: Window) -> pd.DataFrame:
        # dtype=object: None stays None (not NaN or NaT) and integers stay
        # integers, which is what COPY needs for the nullable columns.
        return pd.DataFrame(scan(CAPTURE_DIR), columns=self.table.column_names, dtype=object)

    def frames(self, db, window: Window) -> Iterator[pd.DataFrame]:
        frame = self.fetch(window)
        yield frame
        if frame.empty:
            logger.warning("No recording in %s", CAPTURE_DIR)
            return
        found = [feed_health(CAPTURE_DIR, pair, datetime.now(timezone.utc)) for pair in CAPTURE_PAIRS]
        silent = [text for ok, text in found if not ok]
        if silent:
            raise CaptureSilent("; ".join(silent))
