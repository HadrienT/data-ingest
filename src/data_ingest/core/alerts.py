"""Tells the maintainer that a scheduled source started to fail (#174): one
message on the ntfy topic `NTFY_URL`, where quant-platform's alerts go too.

`run_failed` is the DAGs' `on_failure_callback`: Airflow calls it once the last
retry has failed. Without `NTFY_URL`, nothing is sent.

The message leaves the server and anyone who knows the topic reads it: it names
the DAG and the run, never the error, which can hold an address or a query. The
topic's address is the secret, so it is never logged.
"""

from __future__ import annotations

import logging

import requests

from data_ingest import config

logger = logging.getLogger("data_ingest.alerts")

TIMEOUT_S = 10


def run_failed(context) -> None:
    """Sends one message per series of failures: none when the DAG's previous
    run failed too, as some sources run every quarter of an hour."""
    if not config.NTFY_URL or _already_failing(context["ti"]):
        return
    run = context["dag_run"]
    try:
        requests.post(
            config.NTFY_URL,
            data=f"Run {run.run_id}, after its last retry. "
                 "No other message until a run succeeds. The error is in Airflow's log.",
            headers={"Title": f"data-ingest: {run.dag_id} failed", "Priority": "4", "Tags": "rotating_light"},
            timeout=TIMEOUT_S,
        ).raise_for_status()
    except requests.RequestException as exc:
        logger.error("The alert was not sent: %s", type(exc).__name__)


def _already_failing(ti) -> bool:
    """Whether the run before this one failed. Unknown counts as no, so that the
    message is sent: a run started by an Asset has no date to look before."""
    try:
        previous = ti.get_previous_dagrun()
    except Exception as exc:
        logger.warning("The previous run is unknown: %s", type(exc).__name__)
        return False
    return previous is not None and previous.state == "failed"
