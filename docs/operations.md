# Operations

How the stack is scheduled, deployed and updated. First-time setup is in the
[README](../README.md#running-it).

## Scheduling

Airflow is the scheduler — `airflow/dags/data_ingest_dags.py` generates one
DAG per registered source at parse time (`ingest_<source>`, e.g.
`ingest_sp500_prices`), reading each source's `schedule` straight off the
registry, the same "nothing to hand-register" reasoning the engine already
applies everywhere else. A DAG's single task calls `run_source`
(`core/runner.py`) directly, in-process — the same function the CLI's `ingest
run` uses, not a shelled-out copy of it, so there's exactly one place that
knows what "running a source" means.

It runs as `LocalExecutor`: a scheduler, api-server, dag-processor and
triggerer, no Celery/Redis — the workload is a handful of daily batch runs on
one host, and distributing that across workers would be overhead for
identical throughput. Airflow's own metadata lives in a Postgres separate
from the data store (`airflow-postgres`), so its schema migrations can never
touch ingested data.

Retries (3, 2 minutes apart) and a 30-minute timeout per run mirror what the
old systemd unit did. A full backfill (`Window.everything()`, what `--full`
does on the CLI) is a checkbox on "Trigger DAG w/ config" in the UI, not a
flag you have to know to type over SSH; it gets 12 hours, since some sources
take hours over their whole history. The limit is applied inside the task
(`time_limit` in `data_ingest_dags.py`), not as Airflow's per-task
`execution_timeout`, which cannot depend on the run's params.

`catchup` is off, so a host that was down runs each DAG once when it comes
back, over the source's lookback. For a source that declares `catch_up_on`
(the daily price sources), that run starts at the last date stored instead
when it is older: a two-week outage is fetched whole, not left as a hole.

`option_files_check` (`airflow/dags/option_files_dag.py`) is the one DAG of this
repository that is not a source: after each ThetaData load, it checks the
Parquet files of the option history against their registries and the tables
([`option-parquet.md`](option-parquet.md)).

### Alerts

When a source's run fails after its last retry, `core/alerts.py` sends one message
to the ntfy topic `NTFY_URL` of `.env` (#174), the one where quant-platform's alerts
go. Empty, nothing is sent and a failure only shows as a red run in Airflow.

- One message per series of failures: none while the run before failed too. A run
  started by another source's (`options-chain-iv`) or by hand without a date is
  always told.
- It names the DAG and the run, not the error: ntfy.sh is outside the server.
- A scheduler that is stopped sends nothing, nor does a message that could not be
  sent come again (Airflow's task log says so).

The variable is read by the Airflow containers, so after a change:
`scripts/deploy.sh`.

### Jobs for other projects

Two DAGs schedule work that belongs to other repositories and import nothing from
`data_ingest`; they live here because this is where Airflow reads its DAGs.

- `atlas_checks` (daily): checks the Atlas pages against their repositories and the
  host's live state.
- `kbase_regulation_refresh` (first day of the month, 00:00 UTC): refreshes the
  regulation collection of AgenticEnv's knowledge base (fetches the regulators' texts
  again, re-ingests what changed, evaluates; WP21 in AgenticEnv). The work needs the
  host's GPU and AgenticEnv's checkout, so the task only opens an SSH session whose key
  is restricted to one forced command, `infra/scripts/kbase-regulation-refresh.sh`. The
  key, its `authorized_keys` line and the connection `kbase_refresh_ssh` come from
  AgenticEnv's `infra/scripts/install-refresh-access.sh`. No retry: a failed run is
  looked at, not repeated (the script retries each request itself). The summary is in
  the task log and on AgenticEnv#71.

## ThetaData

`options-chain-thetadata` asks a Theta Terminal, ThetaData's local gateway
(a Java program), for the end-of-day chains of the last sessions (#62). The
terminal runs as the compose service `theta-terminal`:

- **`host = "0.0.0.0"` in `config.toml`.** It is the address the terminal
  listens on inside its container. With `127.0.0.1`, as
  ours said until 2027-01-01, every other container is refused, Airflow
  included. Version `20261117` ignored the setting (#50); `20261223` follows
  it, and two collections failed before anyone saw it (#173). After a change,
  `docker compose --profile thetadata restart theta-terminal`.
- **Not reachable from the network.** The service publishes no port: only this
  stack's containers reach it, at `http://theta-terminal:25503`
  (`THETADATA_URL` in the Airflow and `ingest` services). Nothing listens on
  the host's 25503 or 25520.
- **Its files stay on the host.** `THETA_TERMINAL_DIR` (default
  `~/ThetaTerminal`: `ThetaTerminalv3.jar`, `config.toml` and `creds.txt`,
  the account's login) is mounted into a stock Java image
  (`eclipse-temurin:21-jre`), as its owner (`THETA_UID`/`THETA_GID`, 1000 by
  default); nothing of it enters the repository or an image.
- **One terminal per account.** Two terminals logged in with the same
  account log each other out (HTTP 478). The service is behind the compose
  profile `thetadata`, so a deploy never starts it: it is started once by
  hand, and `restart: unless-stopped` keeps it up across reboots.
- **It updates itself at each start**, so a reboot of the server can change its
  behaviour. Two checks see it: the container's healthcheck asks the terminal by
  its network address, as Airflow does (`docker compose ps theta-terminal` says
  `unhealthy`), and `scripts/deploy.sh` says whether Airflow reaches it, without
  failing the deploy. Neither sends an alert; the collection that then fails does
  ("Alerts" above).
- **The version is not pinned.** ThetaData's way to avoid the updates is to run
  the jar of one version, from the `lib` directory beside `ThetaTerminalv3.jar`
  ([Getting Started](https://thetadata.net/docs/Articles/Getting-Started/Getting-Started.html),
  read on 2027-01-01), instead of the launcher. Not done, and not tried here: how
  long ThetaData's servers accept an old version is not documented, and the
  launcher's fallback to the previous version would be lost.

A change of the service in `docker-compose.yml` reaches the running terminal only
when it is started again with the first command below: a deploy leaves it alone.

```bash
docker compose --profile thetadata up -d theta-terminal    # start (once)
docker compose logs -f theta-terminal                      # its log
docker compose exec airflow-scheduler curl -s -o /dev/null -w '%{http_code}\n' \
  'http://theta-terminal:25503/v3/option/history/eod?symbol=SPY&expiration=*&start_date=20261211&end_date=20261211&max_dte=3&strike_range=1&format=csv'
```

From the host's command line (no published port), run the source in a
compose container: `docker compose run --rm ingest run options-chain-thetadata`.

**When a session is served.** ThetaData builds its end-of-day report at
17:15 New York; the free account serves it with a day's delay. The DAG runs
at 06:30 New York, Tuesday to Saturday, for every session since the last one
stored; a session the terminal does not serve yet fails the run (and its
retries), loudly, and the next run asks for it again.

## Backfilling the swap curves

`rates.dtcc_swap_rates` holds the dollar curve from 2024-09-30 and the two euro
ones only from 2026-07-01 (#123). DTCC's files leave the free archive after
about two years, one more day every day. **Run the 2025 blocks before 1 January
2027.** On 23 December 2026 the file of 20 December 2024 was in cold storage
and the one of 21 December 2024 could still be read. That fits a rule of 730
days after the file is written (the night after its day), rounded up to
midnight UTC: an inference from a few files, not something DTCC says. By it,
the file of 1 January 2025 leaves around 3 January 2027 and the one of 30
January 2025 around 1 February 2027.

From `~/data-ingest`, once this version is deployed (`docker compose run --rm
--no-deps ingest run --help` then lists `--product`). `--no-deps` leaves the
database's container alone.

First the dry run, over every curve, the dollar one included. It writes
nothing:

```bash
cd ~/data-ingest
swaps() { docker compose run --rm --no-deps ingest run dtcc-swap-rates "$@"; }
swaps --since 2025-01-30 --until 2025-01-30 --dry-run
swaps --since 2025-06-02 --until 2025-06-13 --dry-run
```

**Go on only if `different` is 0 on the dollar line** (165 rows identical over
those two commands, as on 2026-12-23) and the days read are all "with a file".
Anything else means that the files or the parser changed since the rows were
stored: find out which first.

Then the writes, in the same shell, of the euro curves only:

```bash
euro() { swaps --product "NA/Swap OIS EUR" --product "NA/Swap Fxd Flt EUR" "$@"; }

# The eleven days of #123.
euro --since 2025-01-30 --until 2025-01-30
euro --since 2025-06-02 --until 2025-06-13

# The whole of 2025 and the first half of 2026, a quarter at a time, oldest
# first: those are the files that leave next.
for quarter in "2025-01-01 2025-03-31" "2025-04-01 2025-06-30" "2025-07-01 2025-09-30" \
               "2025-10-01 2025-12-31" "2026-01-01 2026-03-31" "2026-04-01 2026-06-30"; do
  euro --since "${quarter% *}" --until "${quarter#* }" || break
done
```

Each block ends with a summary, `N day(s) read: N with a file, 0 without`. Read
it: a block fails, and the loop stops, when no weekday of it had a file, but
not when only some are missing. To check what was written, run the dry run
again over the same days: every euro row is then identical.

**The dry run** downloads and parses the files as a run does, then compares the
rows with the stored ones: per product, how many are new, identical and
different, how many are stored but no longer given by the files (a run leaves
those as they are), and the largest difference in basis points. Its connection
is read-only, so Postgres itself refuses a write. It prints counts and
differences, never a rate, so it can be pasted into an issue. On 2026-12-23 the
210 dollar rows of the eleven days above and of 17, 18 and 21 December 2026
came out identical to the last bit, as did the 77 euro rows of those three
December days.

**`--product`** limits a run to the curves it names. Without it, a run writes
the three of them, the dollar one included, which is what the scheduled run
wants.

**Every day of the range gets a line in the log**: how many tenors of each
product, or why there is no file (`not published`; `in cold storage`: lost;
`refused`: the answer did not come from the archive but from a proxy or a
block, try again later). The files of weekends exist and almost never give a
rate. On most US holidays there are euro rates and no dollar one; on 25
December, none at all.

**It can be stopped and run again.** Each day is written in a transaction of
its own: a run that stops, on Ctrl-C or a network error, keeps the days it
wrote. Run the same command again, or start from the last day in the log with
`--since`: rows already there are written over with the same values.

**A file that cannot be read** stops the run with an error that names its day.
Run the command again once, in case the download was cut short. If it stops on
the same day, go on from the day after with `--since`, and note the day on
#123: it has no rows, and nothing else will say so.

**Time and size**, measured on 2026-12-23: 10 MB and 15 seconds for 2 to 13
June 2025. A file weighs 1.1 MB on average in 2025 and 1.7 MB in the first half
of 2026 (a sample of 78 days), so about 290 MB and 7 minutes for 2025, 210 MB
and 5 minutes for the first half of 2026.

**Optional: the end of 2024.** The files of 23 to 31 December 2024 can still be
saved for the two euro curves, which #123 does not ask for. By the rule above
one of them is lost each day from about 25 December 2026:

```bash
euro --since 2024-12-23 --until 2024-12-31
```

## Backfilling the CDS trades

The deploy creates the DAG paused, like every new one. To start the daily run:

```bash
cd ~/data-ingest
docker compose exec airflow-scheduler airflow dags unpause ingest_dtcc_cds_trades
```

It only looks back a week. DTCC's older files go to cold storage over time: on
27 December 2026 they went back to 2 September 2024, with seven weekdays
between 11 September and 1 October 2024 already lost. So load them once, soon:

```bash
cd ~/data-ingest
cds() { docker compose run --rm --no-deps ingest run dtcc-cds-trades "$@"; }
cds --since 2024-09-02 --until 2024-09-06 --dry-run   # writes nothing
cds --since 2024-09-02
```

The dry run should say "5 day(s) read: 5 with a file". It holds its whole range
in memory: keep it to a few weeks. The real run holds one day, writes it in a
transaction of its own, and can be stopped and run again with the same command.
It ends with the days read and the reason of each one without a file. A few
Sundays have none ("not published"); "in cold storage" means lost.

Measured on 27 December 2026: the 847 days take about four minutes to download
and parse, plus the writes, and give 910,000 rows: some 300 MB, then 130 MB a
year (330 bytes a row, indexes included, on a sample of 19,000).

## Deployment

**Updating is automatic**: merging into `main` deploys. Every two minutes a
systemd user timer runs `scripts/auto-deploy.sh`, which does nothing until
`origin/main` moves, waits for that commit's CI to be green, then
fast-forwards and runs `scripts/deploy.sh`. If the deploy fails (build, Airflow
health, a DAG import error) it goes back to the previous commit, deploys that
again and leaves the unit `failed`; the failed commit is not retried, push a
fix. Each attempt is listed under the repository's *Deployments* on GitHub.

```bash
cp deploy/autodeploy@.service deploy/autodeploy@.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now autodeploy@data-ingest.timer
journalctl --user -u 'autodeploy@*' -f
```

It only acts when this checkout is on a clean `main` (it is also where the
code is written): on a work branch, or with uncommitted changes, it says so in
the journal and waits. The rollback covers the code and the images, not the
data: a table a new source created, or rows it wrote, stay.

A change to the `postgres` service itself (its image, `shm_size`) recreates the
store's container on that deploy: the data stays in the `pgdata` volume, but
every open connection is cut, the quant-modeling site's included. The busy
check only sees Airflow's tasks, not a manual `ingest run` on the host: merge
such a change when no backfill is running.

By hand — the same thing, from `main`:

```bash
scripts/deploy.sh           # pull, rebuild, restart what changed, verify
scripts/deploy.sh --check   # the same checks, nothing built or restarted
```

A restart is not enough: the Airflow image installs `data_ingest` when it is
built, and the DAG file reads the sources from that installed package, so a
new source only appears after a rebuild. The script refuses a branch other
than `main` or uncommitted changes (this checkout is also where the stack
runs), fixes nothing silently (a root-owned `airflow/logs` is reported with
the command to fix it), waits for the four Airflow services to be healthy,
fails on a DAG import error, and lists the DAGs still paused. It never starts
the `ingest` service, whose default command runs every source — which a bare
`docker compose up -d` does.

**Running tasks are not interrupted by the automatic deploy.** Recreating
the Airflow containers kills the tasks running in them: a routine run is
run again by its next schedule, but a backfill of hours is lost. So
`scripts/auto-deploy.sh` first asks `scripts/deploy-busy.sh`, which lists the
DAGs with a running task; while there are any, the deploy waits for a later
tick, six hours at most (`AUTODEPLOY_MAX_DEFER`, in seconds), then goes
ahead. Its journal says what it waits for (`journalctl --user -u
autodeploy@data-ingest`). `scripts/deploy.sh` run by hand does not wait.

It also starts the capture. A deploy that changes the image (any commit that
touches `src/`, `pyproject.toml` or the README) recreates that container: 7 to 20 seconds
of the feed are lost, the day's files say so (a hole, then a fresh book, and
the seconds without data in the sidecar), and the recording goes on in the same
files. The Deribit recorder (`deribit`,
[deribit.md](deribit.md)) is recreated the same way and loses nothing when it
is back within three minutes of a five-minute mark.

The Airflow UI is at `http://127.0.0.1:8080` (login: `AIRFLOW_ADMIN_USER` /
`AIRFLOW_ADMIN_PASSWORD` from `.env`). DAGs start paused; unpause the ones you
want to run on their schedule.

Everything binds to `127.0.0.1`; nothing here is reachable off the server.
