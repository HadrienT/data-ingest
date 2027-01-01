"""One Airflow DAG per registered source, or per batch of sources,
generated from the registry.

Adding a source is still just a new file in `data_ingest/sources/` — nothing
here has to be hand-updated, the same "no list to keep in sync" reasoning
`scripts/install-timer.sh` used to apply to systemd timers now applies to
DAGs. Each DAG has one TaskFlow task that calls `run_source` directly, in
this process: `data_ingest` is installed into the Airflow image (see
`Dockerfile.airflow`), so there is no subprocess/CLI boundary between the
scheduler and the ingestion code.

A source with `inputs` (computed from other sources' tables, such as
`options-chain-iv`) is not on a cron: every DAG's task publishes an Asset,
`data-ingest/<source>`, when it succeeds, and the DAG of a source with inputs
is scheduled on its inputs' Assets, so it runs once all of them have run
since its last run. A day an input fails, it waits for that input's next
success, and its own routine window then covers the days in between.

Sources sharing a `batch` (`Source.batch`) have one DAG, named after the
batch, whose one task runs them one after the other in one process: what
they download from the same upstream is downloaded once. The task runs every
source of the batch even when one fails, then fails if any did, and
publishes every source's Asset when none did.

`retries`/`retry_delay` and the 30-minute limit of a routine run carry over
what the old `data-ingest@.service` systemd unit did (`StartLimitBurst=3`,
`RestartSec=120`, `TimeoutStartSec=1800`). A full run (`{"full": true}`)
reads the whole history and takes hours for some sources
(`options-chain-iv`, `microstructure-*`), so the limit is set inside the task
from its `full` param, `RUN_TIMEOUT` or `FULL_RUN_TIMEOUT`: Airflow's
`execution_timeout` is fixed per task and would kill every full run at 30
minutes, each retry starting over.
"""

from __future__ import annotations

import logging
import signal
from contextlib import contextmanager
from datetime import timedelta

import pendulum
from airflow.sdk import DAG, Asset, Param, task

from data_ingest.config import dsn
from data_ingest.core.alerts import run_failed
from data_ingest.core.database import Database
from data_ingest.core.runner import routine_window, run_source
from data_ingest.core.source import Window
from data_ingest.registry import dag_units, get_source

logger = logging.getLogger("data_ingest")

DEFAULT_ARGS = {
    "retries": 3,
    "retry_delay": timedelta(minutes=2),
    "on_failure_callback": run_failed,
}

RUN_TIMEOUT = timedelta(minutes=30)
FULL_RUN_TIMEOUT = timedelta(hours=12)


class RunTimeout(Exception):
    """The run outlived its limit (`RUN_TIMEOUT` or `FULL_RUN_TIMEOUT`)."""


@contextmanager
def time_limit(limit: timedelta):
    """Raises `RunTimeout` in the block once `limit` has passed. The task
    body runs in the main thread of its own process, as Airflow's own
    `execution_timeout` (SIGALRM as well) requires."""

    def expire(signum, frame):
        raise RunTimeout(f"run exceeded {limit}")

    previous = signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, limit.total_seconds())
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def start_date(source):
    """Fixed, safely-past start date: schedules are daily/weekday crons with
    no backfill semantics of their own (`routine_window` handles a missed
    run: the source's lookback, or everything since the last stored date),
    so catchup stays off and this date only matters as "before which Airflow
    has nothing to schedule". Airflow reads a DAG's cron in its start date's
    time zone: the source's `schedule_timezone`."""
    return pendulum.datetime(2025, 1, 1, tz=source.schedule_timezone)


def asset(source_name: str) -> Asset:
    """The Asset a source's DAG publishes when its run succeeds."""
    return Asset(name=f"data-ingest/{source_name}")


def schedule_of(source):
    """A cron, or the Assets of the source's inputs (all of them)."""
    if source.inputs:
        return [asset(get_source(name).name) for name in source.inputs]
    return source.schedule


def run_unit(source_names, full: bool) -> int:
    """Runs the sources in order, each in its window; raises once all have
    run if any failed."""
    db = Database(dsn())
    written, failed = 0, []
    for name in source_names:
        src = get_source(name)
        window = Window.everything() if full else routine_window(db, src)
        try:
            written += run_source(db, src, window)
        except Exception:
            if len(source_names) == 1:
                raise
            logger.exception("[%s] run failed", name)
            failed.append(name)
    if failed:
        raise RuntimeError(f"failed: {', '.join(failed)}")
    return written


def _build_dag(unit: str, source_names) -> DAG:
    """One DAG for one source or batch. The sources are re-resolved by name
    inside the task body (via `get_source`, the same lookup the CLI uses)
    rather than closed over at build time, since the task runs later, in a
    fresh process.
    """
    sources = [get_source(name) for name in source_names]
    first = sources[0]
    dag_id = f"ingest_{unit.replace('-', '_')}"
    description = first.description if len(sources) == 1 else f"Ingest {', '.join(source_names)}"

    with DAG(
        dag_id=dag_id,
        description=description or f"Ingest {unit}",
        schedule=schedule_of(first),
        start_date=start_date(first),
        catchup=False,
        max_active_runs=1,
        default_args=DEFAULT_ARGS,
        tags=["data-ingest", *sorted({s.table.schema for s in sources})],
        params={"full": Param(False, type="boolean", title="Backfill the entire history")},
    ) as dag:

        # `params` is a recognized Airflow context key: TaskFlow injects the
        # DAG run's resolved params dict when a parameter is named `params`,
        # so `full` arrives as a native bool from the "Trigger DAG w/ config"
        # form — no Jinja templating of a CLI flag through a shell string.
        @task(task_id="run", outlets=[asset(name) for name in source_names])
        def run(params: dict) -> int:
            full = bool(params.get("full"))
            with time_limit(FULL_RUN_TIMEOUT if full else RUN_TIMEOUT):
                return run_unit(source_names, full)

        run()

    return dag


for _unit, _members in dag_units():
    _dag = _build_dag(_unit, [s.name for s in _members])
    globals()[_dag.dag_id] = _dag
