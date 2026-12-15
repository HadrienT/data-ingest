#!/usr/bin/env bash
# Is a restart of the stack going to kill work in progress? Read by
# scripts/auto-deploy.sh before it deploys (its "busy gate").
#
# Prints the DAGs with a running task and exits 0 when there are any; exits 1
# when nothing runs, or when Airflow's database cannot be asked (a stack that
# is down has nothing to interrupt).
#
# Why: a deploy recreates the Airflow containers, and a task running in them
# dies with them. A short routine run is simply run again by its next
# schedule, but a backfill of hours (`--full`) is lost, and its DAG run is
# left "running" until Airflow notices it is gone (2026-12-15: the backfills of
# microstructure-bars, microstructure-costs and options-chain-iv, killed by
# three deploys in a row).
set -uo pipefail
cd "$(dirname "$0")/.."

running="$(docker compose exec -T airflow-postgres psql -U airflow -d airflow -Atc \
  "SELECT string_agg(DISTINCT dag_id, ' ') FROM task_instance WHERE state = 'running'" 2>/dev/null)" || exit 1
[[ -n "$running" ]] || exit 1
echo "$running"
