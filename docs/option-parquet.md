# The option history in Parquet files

`options.chain_history` and `options.chain_history_iv` take about 76 GB of
Postgres's 84 (28 December 2026). The same rows take 5.5 GB as Parquet files, and
are read faster over long periods. `OPTION_STORE` says where they are written and
read, so that they can leave Postgres one step at a time. Everything else stays
there, their small companions included: the registries `chain_history_loads` and
`chain_history_iv_loads`, `chain_history_iv_expiries` and
`chain_history_iv_dividends`.

Measured on the server on 28 December 2026, 600 sessions of OptionsDX (July 2021
to December 2023), DuckDB held to 1 GB and four threads. The GPU tests ran beside
it, and Postgres used one process with today's key:

| ^SPX, 5.3 M vols | Parquet, a file a month | Postgres |
|---|---|---|
| six columns, loaded at once | 1.0 s, 918 MB | 45 s |
| the same, a month at a time | 1.5 s, 188 MB | |
| up to 60 days, strikes within 10 % | 0.5 s, 448 MB | 30 to 35 s |

The memory is the whole Python process's. For one session, Postgres is as good.

The first whole copy, the same evening: 47 minutes, 2,567 files, 53,451
sessions, 253.9 M rows, 5.54 GB. Every session was compared as it was written,
then one in ten once more against Postgres, with the row counts of both tables:
no difference.

## The files

```
<PARQUET_DIR>/<table>/<source>/<ticker>/<YYYY-MM>.parquet
data/parquet/chain_history_iv/optionsdx/^SPX/2021-07.parquet
```

The columns are the table's, `source` and `ticker` included. Rows are in the
order date, expiry, root, option type, strike. The footer (`data_ingest.copied_from`)
lists the sessions with their row count and the `loaded_at` of their row in the load
registry. **A file is good when its footer says what the registry says**: a reader
refuses anything else. Every page of a file has a checksum, which readers verify: a
flipped bit in the data is an error, not another price. The checksum does not cover
the few bytes of a page's header nor the footer: damage there is nearly always an
error too, but only a comparison with the backup proves a file intact. (Format 2 of the footer: the
files copied before 29 December 2026 are of format 1, and `copy` writes them again.)

They belong to `AIRFLOW_UID` and every user of the machine may read them, whatever
the writer's umask: quant-modeling's container runs as another user. `copy` gives
that right again to files that lack it.

## The settings

| `OPTION_STORE` | The loads and the vols write | They read | Back to the previous step |
|---|---|---|---|
| `postgres` (default) | the tables | the tables | |
| `both` | the tables and the files | the tables | the setting |
| `files-first` | the tables and the files | the files | the setting |
| `files` | the files | the files | `parquet-copy restore`: see "Going back" |

`PARQUET_DIR` is the folder, `PARQUET_MIN_FREE_GB` the free disk under which
nothing is written (the run fails). The two consumers have their own setting, to be
switched apart: `QM_OPTION_HISTORY` in quant-modeling, `QR_OPTION_HISTORY` in
quant-research (`postgres`, or `files`).

A write changes the registry and the tables in a transaction, prepares every file
under a temporary name, reads each back, gives them their names, then commits. A
crash between the names and the commit leaves files ahead of the registry: readers
refuse those sessions, and the load or the computation is due again. After a forced
one (`--full`), nothing is due: run it again, or `copy` while the tables are written.

A recompute of the vols writes a month of a source at a time, in one transaction. A
stopped one computes again at most the months in hand. A process holds up to a
gigabyte then: on the server, `CHAIN_HISTORY_IV_WORKERS=12`, not 24.

## The commands

```bash
ingest parquet-copy copy                    # writes the months that differ from Postgres, no other
ingest parquet-copy verify --every 10       # compares one session in ten with Postgres, and the row counts
ingest parquet-copy verify --loaded-since 2027-01-04   # every session loaded or computed since
ingest parquet-copy status                  # every file against its registry, from the footers only
ingest parquet-copy check [FOLDER]          # reads every file whole, checksums included; needs no table
ingest parquet-copy restore [--loaded-since 2027-01-04]   # gives the tables the rows of the files
```

On the host: `docker compose run --rm ingest parquet-copy status`. The service runs
as Airflow does (`AIRFLOW_UID`), since both write the files. Add
`--min-memory-gb 2` when a GPU suite runs beside it.

`copy` fills the files the first time, and repairs them while Postgres has the rows.
It compares each file's footer with the registry, so it resumes, adds a day or takes
in a recompute. If Postgres no longer has a session the files hold, the file stays
and the command fails; `--prune` accepts the loss. `copy` refuses to run with
`OPTION_STORE=files`: the tables are then the older side.

The DAG `option_files_check` runs after each load of `options-chain-thetadata`. It
fails when a file is not what its registry says and, while both sides are written,
when a session loaded in the last seven days differs. With `files` it reads every
file whole. With `postgres` it does nothing. **A new DAG starts paused**: unpause it at the step `both`.

## The switch

The order matters: a step starts when the previous one held.

**A full recompute must not run before the tables are gone** unless the disk has
room for it: it deletes and inserts every row, and the tables grow by up to their
size. After the switch it rewrites files of a few megabytes.

Change the setting in `.env`, then run `scripts/deploy.sh`. **Never a bare `docker
compose up -d`**: it would also start `ingest`, whose default is to run every source.

1. **Deploy** the three repositories with the default settings. The tables stay what
   is written and read. One change: a ticker ThetaData had no data for is asked again
   for five days, and the task is red meanwhile; the hole used to stay, silently.
   `deploy.sh` says so if the files do not belong to `AIRFLOW_UID`, with the command
   that gives them to it.
2. **Fill the files**, still on `postgres`: `ingest parquet-copy copy` writes again
   those of format 1 (all of them, about 50 minutes) and what was loaded since, then
   `ingest parquet-copy verify`, whole.
3. **Both**, `OPTION_STORE=both`. Run `copy` once more, for a load that came in
   between, and unpause `option_files_check`. New sessions add a few megabytes a day.
4. **Read the files**, `OPTION_STORE=files-first`, then `QM_OPTION_HISTORY=files`
   and `QR_OPTION_HISTORY=files`. Keep it at least five sessions with
   `option_files_check` green, and compare the vols computed from either side:
   `python scripts/profile_chain_iv.py days --save old.pkl` with
   `OPTION_STORE=both`, then `--against old.pkl` with `files-first`.
5. **Back up, then the files alone.** While both sides are still written:
   - `ingest parquet-copy verify`, whole;
   - a copy of the files **on another disk**, about 5.6 GB:
     `rsync -a --exclude .locks --exclude .lock --exclude '*.partial' data/parquet/ /other/disk/parquet/`;
   - that copy read back whole: `docker compose run --rm -v
     /other/disk/parquet:/backup:ro ingest parquet-copy check /backup`.

   Then `OPTION_STORE=files`. From here the tables age.
6. **Drop the tables. This cannot be undone**, and needs the maintainer's explicit
   agreement that day. `ingest parquet-copy check` first, on the files and on the
   backup, brought up to date by the same `rsync`.

   ```sql
   -- No CASCADE: a view that still reads them must stop this.
   BEGIN;
   DROP TABLE options.chain_history;
   DROP TABLE options.chain_history_iv;
   COMMIT;
   ```

   The disk is free at once: a drop needs no room and no `VACUUM FULL`. A process
   that lost its setting then refuses to run, rather than create empty tables.

From then on the files are the only copy on that disk: repeat the `rsync` on a
schedule. A backup is not a mirror: without `--delete`, so that a file lost here is
not removed there.

## Going back

From `both` or `files-first`, set the previous value. From `files`, the tables miss
what was loaded and hold the old rows of what was computed again:

1. `OPTION_STORE=files-first`: both sides are written again, the files are read.
2. `ingest parquet-copy restore` replaces, in the tables, every session that differs
   from the files; `--loaded-since` the day `files` was set makes it short. It creates
   the tables again if they were dropped: that needs their 76 GB.
3. `ingest parquet-copy verify`, whole, then `OPTION_STORE=both` or `postgres`.

**Do not skip 2, and do not run `copy` before it is clean.** A computation that finds
no row for a session of the registry fails, but a session computed again under `files`
still has its old rows in the tables: they would be read, or copied over the good
file, without an error. A file `restore` refuses comes back from the backup.

A session removed under `files` (its recompute kept no quote) is not removed from the
tables by `restore`; `verify` then reports it. Delete its rows by hand.

## Reading it in a backtest

Code of the three repositories reads the files through
`data_ingest/options/option_files.py`, of which quant-modeling and quant-research
hold a copy: it checks them against the registry. For a notebook, this needs
`duckdb` and nothing else; a month with no file is an error, but nothing says that
the file is up to date.

```python
from pathlib import Path

import duckdb


def months(root, table, source, ticker, first, last, columns, where="TRUE", memory="1GB", threads=4):
    """Yields (month, {column: array}) from `first` to `last` (YYYY-MM), in date order."""
    con = duckdb.connect(config={"memory_limit": memory, "threads": threads})
    year, month = map(int, first.split("-"))
    while (name := f"{year:04d}-{month:02d}") <= last:
        path = Path(root, table, source, ticker, f"{name}.parquet")
        if not path.exists():
            raise FileNotFoundError(path)
        query = f"SELECT {', '.join(columns)} FROM read_parquet(?) WHERE {where} ORDER BY date, expiry, root, option_type, strike"
        yield name, con.execute(query, [str(path)]).fetchnumpy()
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
```

```python
for month, quotes in months("data/parquet", "chain_history_iv", "optionsdx", "^SPX", "2021-07", "2023-12",
                            ["date", "expiry", "option_type", "strike", "mid", "implied_vol"],
                            where="ttm <= 60 / 365.0 AND abs(log_moneyness) <= 0.1"):
    ...
```

- `memory_limit` bounds DuckDB, **not the arrays it hands over**: loading all of
  ^SPX at once takes several gigabytes whatever the limit.
- Backtests in parallel each hold their own month. Divide `threads` and `memory`
  by their number, or load once and share.
- A column holding NULL comes back as a masked array.
- The forwards and discounts (`chain_history_iv_expiries`), the settlements and
  the closes are small and stay in Postgres only.
