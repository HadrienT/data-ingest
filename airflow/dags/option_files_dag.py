"""Checks the Parquet files of the option history (docs/option-parquet.md) once
ThetaData's chains of the day are stored.

The loads write the files themselves, so this repairs nothing: it fails when a
file is not what its load registry says and, while Postgres has the rows too,
when a session loaded or computed in the last days is not the same on both
sides, value by value. Once the files are alone, every one is read whole, each
page against its checksum. With `OPTION_STORE=postgres` there is nothing to check.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pendulum
from airflow.sdk import DAG, Asset, task

from data_ingest.config import dsn
from data_ingest.core.alerts import run_failed
from data_ingest.options import option_store, parquet_copy

#: A weekend, a holiday and a failed run apart.
DAYS_COMPARED = 7

with DAG(
    dag_id="option_files_check",
    description="The Parquet files of the option history against their registries and the tables",
    schedule=[Asset(name="data-ingest/options-chain-thetadata")],
    start_date=pendulum.datetime(2025, 1, 1, tz="America/New_York"),
    catchup=False,
    max_active_runs=1,
    default_args={
        "retries": 1,
        "retry_delay": timedelta(minutes=10),
        "execution_timeout": timedelta(hours=2),
        "on_failure_callback": run_failed,
    },
    tags=["data-ingest", "options"],
) as dag:

    @task(task_id="check")
    def check() -> str:
        store = option_store.store()
        if not store.writes_files:
            return "OPTION_STORE=postgres: no file to check"
        with parquet_copy.connect(dsn()) as conn:
            if store.writes_tables:
                since = datetime.now(timezone.utc).date() - timedelta(days=DAYS_COMPARED)
                report = parquet_copy.verify(conn, option_store.root(), loaded_since=since)
            else:
                report = parquet_copy.check(conn, option_store.root())
        if report.problems:
            raise RuntimeError(f"{len(report.problems)} problem(s): " + "; ".join(report.problems[:20]))
        return f"{report.current} files as their registry says, {report.sessions} sessions compared"

    check()
