"""The parameters of each recorded order book day, kept when its events are
deleted: how far aggressive orders reach, volatility, spread, price impact.

The capture removes a day after two weeks (`CAPTURE_MAX_DAYS`). The night
after a day closes, this replays it with the calibration of
`quant-microstructure` (`quantmicrostructure.calibration`, its ADR-016, where
the estimators, their assumptions and their validation are written) and
stores what it finds. No estimator lives here: this chooses the days and
writes the rows.

One row per parameter, for the UTC day (`hour` = -1) and for each of its
hours (0 to 23): about 620 rows a day. A long table rather than a wide one, so
that a parameter added there needs no migration here.

- `value`, with `low` and `high`, its 95 % interval by block bootstrap within
  the period; all three NULL when the period cannot give it (too few orders, no
  trusted book), and the interval alone NULL when it cannot be drawn. For the
  day only, `quality.*` (events, gaps, resets, seconds of unknown book) and
  `recorder.*` (what the capture counted) come as values without an interval;
  so do `orders`, `orders_fitted`, `exp_ks`, `exp_r2` and `quoted_seconds`.
- `library_sha`: the commit of quant-microstructure that computed the row.

Units: prices in ticks (0.01 dollar on BTC/USD), quantities in coins, seconds.

The library is only installed in the Airflow image, at the commit pinned in
`Dockerfile.airflow`. A day takes about a minute, one core at the lowest
priorities and 100 MB: it runs in a process of its own (`calibrate`), one day
after the other. Days calibrated
elsewhere are loaded with `scripts/load_microstructure_calibration.py`.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterator, List, Optional

import pandas as pd

from ..capture.files import events_file, stem_of
from ..config import CAPTURE_DIR
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.microstructure_calibration")

WHOLE_DAY = -1
#: The version of the result file this reads.
RESULT_VERSION = 1


def rows_of(result: dict) -> List[tuple]:
    """The rows of one calibrated day, a result file of `qm-calibrate-day`."""
    if result["version"] != RESULT_VERSION:
        raise ValueError(f"calibration result of version {result['version']}, this reads {RESULT_VERSION}")
    key = (result["venue"], result["pair"], date.fromisoformat(result["day"]))
    sha = result["library"]["git_sha"]
    rows: List[tuple] = []

    def add(hour: int, name: str, value, low=None, high=None) -> None:
        numbers = (None if x is None else float(x) for x in (value, low, high))
        rows.append((*key, hour, name, *numbers, sha))

    for name, interval in result["parameters"].items():
        add(WHOLE_DAY, name, *interval)
    for name, value in result["fit"].items():
        add(WHOLE_DAY, name, value)
    for group in ("quality", "recorder"):
        for name, value in result[group].items():
            add(WHOLE_DAY, f"{group}.{name}", value)
    for hour, found in enumerate(result["hours"]):
        for name, interval in zip(result["hour_names"], found["values"]):
            add(hour, name, *interval)
        for name, value in found.items():
            if name != "values":
                add(hour, name, value)
    return rows


#: numpy starts one thread per core of the machine unless told otherwise before
#: it is imported, and here it already is (pandas): hence another process.
ONE_THREAD = {name: "1" for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")}


def calibrate(events: Path) -> dict:
    """The result file of one day, computed by the library's own command in a
    process limited to one thread of linear algebra, at nice 15."""
    with tempfile.TemporaryDirectory() as out:
        command = ["nice", "-n", "15", sys.executable, "-m", "quantmicrostructure.calibration",
                   str(events), "--out", out, "--jobs", "1"]
        done = subprocess.run(command, env=os.environ | ONE_THREAD, capture_output=True, text=True)
        if done.returncode:
            raise ValueError((done.stdout + done.stderr).strip()[-2000:])
        logger.info(done.stdout.strip())
        (result,) = Path(out).rglob("*.json")
        return json.loads(result.read_text())


def closed_days(root: Path, since: Optional[date], today: date) -> Iterator[Path]:
    """The event files of the days from `since` to the day before `today`."""
    for path in sorted(root.glob("*/*/*.json")):
        try:
            day = date.fromisoformat(json.loads(path.read_text())["day"])
        except (OSError, ValueError, KeyError) as exc:
            logger.warning("Skipping %s: %s", path, exc)
            continue
        if day < today and (since is None or day >= since):
            events = events_file(stem_of(path))
            if events is not None:
                yield events


class MicrostructureCalibration(Source):
    name = "microstructure-calibration"
    description = "Daily and hourly calibration of the recorded order books (fill intensity, volatility, impact)"
    write_mode = WriteMode.UPSERT
    # After microstructure-costs, once the day just over is compressed.
    schedule = "20 1 * * *"
    lookback_days = 2
    catch_up_on = "date"

    table = TableSpec(
        schema="microstructure",
        name="daily_calibration",
        columns=(
            Column("venue", "TEXT", nullable=False),
            Column("pair", "TEXT", nullable=False),
            Column("date", "DATE", nullable=False),
            Column("hour", "SMALLINT", nullable=False),
            Column("parameter", "TEXT", nullable=False),
            Column("value", "DOUBLE PRECISION"),
            Column("low", "DOUBLE PRECISION"),
            Column("high", "DOUBLE PRECISION"),
            Column("library_sha", "TEXT", nullable=False),
        ),
        primary_key=("venue", "pair", "date", "hour", "parameter"),
        indexes=(("date",),),
    )

    def frame(self, rows: List[tuple]) -> pd.DataFrame:
        # dtype=object: None stays None, which COPY writes as NULL.
        return pd.DataFrame(rows, columns=self.table.column_names, dtype=object)

    def days(self, window: Window, today: Optional[date] = None) -> Iterator[pd.DataFrame]:
        today = today or datetime.now(timezone.utc).date()
        failed = []
        for events in closed_days(CAPTURE_DIR, None if window.full else window.start, today):
            try:
                rows = rows_of(calibrate(events))
            except (OSError, EOFError, ValueError, KeyError) as exc:
                logger.error("Cannot calibrate %s: %s", events, exc)
                failed.append(events.name)
                continue
            yield self.frame(rows)
        if failed:
            # The other days are written. The run must still be seen to fail:
            # in two weeks the events of these are gone.
            raise RuntimeError(f"not calibrated: {', '.join(failed)}")

    def frames(self, db, window: Window) -> Iterator[pd.DataFrame]:
        yield from self.days(window)

    def fetch(self, window: Window) -> pd.DataFrame:
        parts = list(self.days(window))
        return pd.concat(parts, ignore_index=True) if parts else self.frame([])
