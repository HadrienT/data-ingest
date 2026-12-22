#!/usr/bin/env python3
"""Load days calibrated outside Airflow into microstructure.daily_calibration.

    python scripts/load_microstructure_calibration.py ~/quant-microstructure/calibration

reads the result files of `qm-calibrate-day` (files, or directories searched
for `*.json`) and upserts their rows, one transaction a day. For the days
calibrated by hand before the scheduled source existed, whose events are gone.
Reads the same PG* variables as `ingest`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.core.runner import run_source
from data_ingest.core.source import Window
from data_ingest.sources.microstructure_calibration import MicrostructureCalibration, rows_of


class FromFiles(MicrostructureCalibration):
    def __init__(self, files):
        self.files = files

    def frames(self, db, window):
        for path in self.files:
            yield self.frame(rows_of(json.loads(path.read_text())))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("paths", nargs="+", type=Path)
    files = []
    for path in parser.parse_args().paths:
        files += sorted(path.rglob("*.json")) if path.is_dir() else [path]
    rows = run_source(Database(dsn()), FromFiles(files), Window.everything())
    print(f"{rows} rows from {len(files)} days")


if __name__ == "__main__":
    main()
