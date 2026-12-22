"""The catalogue of the Deribit recordings: one row per day of option boards
and per day of option trades, with what is missing from it.

The files are the source of truth (`deribit/`, docs/deribit.md) and the
database only describes them, as `capture-catalogue` does for the order book:
the recorder does not touch Postgres, and this run reads the sidecars it
writes.

`expected`, `taken` and `partial` count the boards of a day (288 slots);
they are NULL for the trades. `missing` counts what the day lacks: boards not
taken, or trade numbers the archive does not have. `missing_detail` lists
them, as JSON: `[["0405", "recorder not running"], ...]` or `[["BTC-8JAN27-55000-P",
12, 13], ...]` (contract, first and last missing number). `path` is NULL for
a day without a file: removed to make room, lost, or never recorded.

The run fails, after writing, when a recorder is late: Airflow then shows it
even where nothing probes the service.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterator, List, Optional

import pandas as pd

from ..config import DERIBIT_DIR
from ..core.source import Source, Window
from ..core.spec import Column, Dataset, TableSpec, WriteMode
from ..deribit.files import BOARDS, TRADES, day_file, read_json, sidecars
from ..deribit.service import CURRENCY, health

logger = logging.getLogger("data_ingest.deribit_files")


class RecorderLate(RuntimeError):
    """A Deribit recorder has not recorded for too long."""


def _time(ms: Optional[int]) -> Optional[datetime]:
    return None if ms is None else datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


def catalogue_row(root: Path, kind: str, sidecar: dict) -> tuple:
    day = date.fromisoformat(sidecar["day"])
    path = day_file(root, kind, sidecar["currency"], day)
    boards = kind == BOARDS
    missing = sidecar["missing"]
    return (
        kind, sidecar["currency"], day,
        str(path.relative_to(root)) if path.exists() else None,
        sidecar["bytes"], sidecar["rows"],
        sidecar["expected"] if boards else None,
        sidecar["taken"] if boards else None,
        len(sidecar["partial"]) if boards else None,
        len(missing) if boards else sum(last - first + 1 for _, first, last in missing),
        json.dumps(missing) if missing else None,
        None if boards else sidecar["repaired"],
        _time(sidecar.get("first_ts")), _time(sidecar.get("last_ts")),
        sidecar["closed"] if boards else True,
    )


def scan(root: Path) -> List[tuple]:
    return [catalogue_row(root, kind, read_json(path))
            for kind in (BOARDS, TRADES) for path in sidecars(root, kind, CURRENCY)]


class DeribitFiles(Source):
    name = "deribit-files"
    description = "Catalogue of the recorded Deribit option boards and trades: size, rows, what is missing"
    write_mode = WriteMode.UPSERT
    schedule = "*/30 * * * *"

    table = TableSpec(
        schema="microstructure",
        name="deribit_files",
        columns=(
            Column("dataset", "TEXT", nullable=False),
            Column("currency", "TEXT", nullable=False),
            Column("date", "DATE", nullable=False),
            Column("path", "TEXT"),
            Column("bytes", "BIGINT"),
            Column("rows", "BIGINT", nullable=False),
            Column("expected", "INTEGER"),
            Column("taken", "INTEGER"),
            Column("partial", "INTEGER"),
            Column("missing", "INTEGER", nullable=False),
            Column("missing_detail", "TEXT"),
            Column("repaired", "INTEGER"),
            Column("first_ts", "TIMESTAMPTZ"),
            Column("last_ts", "TIMESTAMPTZ"),
            Column("closed", "BOOLEAN", nullable=False),
        ),
        primary_key=("dataset", "currency", "date"),
    )
    coverage = (
        Dataset("deribit-option-boards", where=(("dataset", BOARDS),)),
        Dataset("deribit-option-trades", where=(("dataset", TRADES),)),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        # dtype=object: see capture-catalogue.
        return pd.DataFrame(scan(DERIBIT_DIR), columns=self.table.column_names, dtype=object)

    def frames(self, db, window: Window) -> Iterator[pd.DataFrame]:
        frame = self.fetch(window)
        yield frame
        if frame.empty:
            logger.warning("No Deribit recording in %s", DERIBIT_DIR)
            return
        late = [text for ok, text in health(DERIBIT_DIR, datetime.now(timezone.utc)).values() if not ok]
        if late:
            raise RecorderLate("; ".join(late))
