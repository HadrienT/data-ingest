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
refuses anything else.

## The settings

| `OPTION_STORE` | The loads and the vols write | They read | Back to the previous step |
|---|---|---|---|
| `postgres` (default) | the tables | the tables | |
| `both` | the tables and the files | the tables | the setting |
| `files-first` | the tables and the files | the files | the setting |
| `files` | the files | the files | the setting, then the sessions loaded since are missing from the tables |

`PARQUET_DIR` is the folder, `PARQUET_MIN_FREE_GB` the free disk under which
nothing is written (the run fails). The two consumers have their own setting, to be
switched apart: `QM_OPTION_HISTORY` in quant-modeling, `QR_OPTION_HISTORY` in
quant-research (`postgres`, or `files`).

A write changes the registry and the tables in a transaction, prepares every file
under a temporary name, reads each back, gives them their names, then commits. A
crash between the names and the commit leaves files ahead of the registry: readers
refuse those sessions, and the load, not registered, is due again.

A recompute of the vols writes a month of a source at a time, in one transaction. A
stopped one computes again at most the months in hand.

## The commands

```bash
ingest parquet-copy copy                    # writes the months that differ from Postgres, no other
ingest parquet-copy verify --every 10       # compares one session in ten with Postgres, and the row counts
ingest parquet-copy verify --loaded-since 2027-01-04   # every session loaded or computed since
ingest parquet-copy status                  # every file against its registry, from the footers only
```

On the host, as the files' owner (`AIRFLOW_UID`):
`docker compose run --rm --user "$(id -u):0" ingest parquet-copy status`. Add
`--min-memory-gb 2` when a GPU suite runs beside it.

`copy` fills the files the first time, and repairs them while Postgres has the rows.
It compares each file's footer with the registry, so it resumes, adds a day or takes
in a recompute. If Postgres no longer has a session the files hold, the file stays
and the command fails; `--prune` accepts the loss. `copy` and `verify` refuse to run
with `OPTION_STORE=files`.

The DAG `option_files_check` runs after each load of `options-chain-thetadata`. It
fails when a file is not what its registry says and, while both sides are written,
when a session loaded in the last seven days differs. With `postgres` it does
nothing. **A new DAG starts paused**: unpause it at the step `both`.

## The switch

The order matters: a step starts when the previous one held.

**A full recompute must not run before the tables are gone** unless the disk has
room for it: it deletes and inserts every row, and the tables grow by up to their
size. After the switch it rewrites files of a few megabytes.

1. **Deploy** the three repositories with the default settings. Nothing changes.
2. **Both.** `OPTION_STORE=both` in `.env`, `docker compose up -d`, then `ingest
   parquet-copy copy`, which takes in what was loaded since the last copy, and
   `ingest parquet-copy verify`, whole this time. Unpause `option_files_check`. New
   sessions add a few megabytes a day.
3. **Read the files**, `OPTION_STORE=files-first`, then `QM_OPTION_HISTORY=files`
   and `QR_OPTION_HISTORY=files`. Keep it at least five sessions with
   `option_files_check` green, and compare the vols computed from either side:
   `python scripts/profile_chain_iv.py days --save old.pkl` with
   `OPTION_STORE=both`, then `--against old.pkl` with `files-first`.
4. **Files alone**, `OPTION_STORE=files`: only when the step 5 is agreed, since
   from here the tables age.
5. **Drop the tables. This cannot be undone.** Before it:
   - `ingest parquet-copy verify`, whole, the day `files` is set, before setting it;
   - a backup of the files **on another disk**, about 5.6 GB, read back:
     `rsync -a data/parquet/ /other/disk/parquet/`, then
     `ingest parquet-copy verify /other/disk/parquet` against the tables (mount it in
     the container: `-v /other/disk/parquet:/backup:ro ... verify /backup`);
   - the maintainer's explicit agreement.

   ```sql
   -- No CASCADE: a view that still reads them must stop this.
   BEGIN;
   DROP TABLE options.chain_history;
   DROP TABLE options.chain_history_iv;
   COMMIT;
   ```

   The disk is free at once: a drop needs no room and no `VACUUM FULL`.

From then on the files are the only copy on that disk: repeat the `rsync` on a
schedule. A backup is not a mirror: without `--delete`, so that a file lost here is
not removed there.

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
