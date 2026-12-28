"""Brings the Parquet copy of the option history up to date
(docs/option-parquet.md) once ThetaData's chains of the day are stored.

`copy` compares every file with the load registries, so the same run also takes
in a recompute or a backfill made by hand since the last one. It fails, and
leaves the files as they are, when Postgres lost sessions the copy has: whether
to follow is a person's decision (`ingest parquet-copy copy --prune`).
"""

from __future__ import annotations

from datetime import timedelta

import pendulum
from airflow.sdk import DAG, Asset, task

from data_ingest.config import PARQUET_DIR, PARQUET_MIN_FREE_GB, dsn
from data_ingest.options import parquet_copy

with DAG(
    dag_id="parquet_copy",
    description="Parquet copy of the option history, after the day's chains",
    schedule=[Asset(name="data-ingest/options-chain-thetadata")],
    start_date=pendulum.datetime(2025, 1, 1, tz="America/New_York"),
    catchup=False,
    max_active_runs=1,
    # The whole copy took 47 minutes (28 December 2026); a day writes a few files.
    default_args={"retries": 1, "retry_delay": timedelta(minutes=10), "execution_timeout": timedelta(hours=2)},
    tags=["data-ingest", "options"],
) as dag:

    @task(task_id="copy")
    def copy() -> int:
        limits = parquet_copy.Limits(min_free_gb=PARQUET_MIN_FREE_GB, min_memory_gb=5.0, max_copy_gb=9.0)
        with parquet_copy.connect(dsn()) as conn:
            report = parquet_copy.copy(conn, PARQUET_DIR, limits=limits)
        if report.problems:
            raise RuntimeError("; ".join(report.problems[:20]))
        return report.written

    copy()
