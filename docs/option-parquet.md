# The Parquet copy of the option history

`options.chain_history` and `options.chain_history_iv` are also kept as Parquet
files, for the reads that cross years: backtests and studies. **Postgres stays
the reference**: every load and every computation writes there, and the files
only follow. Nothing reads them yet.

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
lists the sessions with their row count and the `loaded_at` of the load registry
they were copied from.

## Keeping it up to date

```bash
ingest parquet-copy copy                 # writes the months that differ from Postgres, no other
ingest parquet-copy verify --every 10    # compares one session in ten with Postgres, and the row counts
ingest parquet-copy status               # what is up to date, from the footers only
```

`copy` compares each file's footer with `chain_history_loads` and
`chain_history_iv_loads`. A month is stale when a session was added, loaded
again or recomputed. So the same command makes the copy, resumes it, adds a day
and follows a recompute.

- **Every day**: the DAG `parquet_copy` runs it after `options-chain-thetadata`.
  A new DAG starts paused: unpause it once the first copy is made.
- **After a recompute or a backfill**: the next daily run takes it in. To have it
  at once, run `ingest parquet-copy copy` when the recompute is over. During a
  recompute a copy is as mixed as the table is: some months old, some new.
- **On the host**, as the files' owner (`AIRFLOW_UID`):
  `docker compose run --rm --user "$(id -u):0" ingest parquet-copy status`.

A month is written beside its file, read back, compared value by value with what
Postgres sent, checked for duplicates and against the registry's counts, then
renamed. A reader never sees half a file. What fails a check is reported and the
old file stays.

If Postgres no longer has a session the copy holds, the file stays and the
command fails, since the copy could be the last one. `--prune` accepts the loss.
A table whose registry is empty removes nothing, with or without `--prune`.

## Reading it in a backtest

Load one month, use it, drop it. This needs `duckdb` and nothing of this
repository; a month with no file is an error, not a hole.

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
