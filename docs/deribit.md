# Deribit option recordings

`ingest deribit-record` (the `deribit` service of `docker-compose.yml`)
records the bitcoin options of Deribit: the whole board every five minutes,
and every trade. No account, no key. Both are for studies of option market
making. Like the [order book capture](order-book-capture.md), it writes files
and does not touch Postgres, so it records through an outage.

```
data/deribit/boards/btc/btc-2026-12-22.parquet             the boards of a day that is over
data/deribit/boards/btc/btc-2026-12-22.json                its sidecar: taken, missing, partial
data/deribit/boards/btc/open/btc-2026-12-22/1905.parquet   one board of the day being recorded
data/deribit/trades/btc/btc-2026-12-21.parquet             the trades of a day
data/deribit/trades/btc/btc-2026-12-21.json                its sidecar
data/deribit/trades/btc/state.json                         how far the archive was read
```

**Parquet files, not Postgres.** The order book capture's reasons hold here too: a
study reads whole days in order, and a recorder that needs no database keeps
going without one. The size settles it. The same rows, measured with the
primary key a table would need, take 175 bytes each in Postgres for the
boards and 141 for the trades, against about 12 and 19 in these files: 49 MB
a day of boards instead of 3. Postgres holds what describes the files.

## Boards

One row per contract and per slot, a multiple of five minutes since midnight
UTC. Prices are in bitcoin per bitcoin of underlying, as Deribit quotes them.

| Column | Type | |
|---|---|---|
| `slot` | timestamp | the board it belongs to |
| `ts` | timestamp | Deribit's own time for this ticker |
| `expiry`, `strike`, `is_call` | date, int32, bool | the contract; options expire at 08:00 UTC |
| `bid`, `bid_size`, `ask`, `ask_size` | double, float | best prices and their sizes (BTC); NULL for a side without an order |
| `mark`, `mark_iv` | double, float | Deribit's mark price and its implied vol, in percent. The mark is rounded to four decimals, coarse for a far strike: price it from `mark_iv` and `underlying` instead |
| `underlying` | double | the forward the mark is computed on, one per expiry |
| `index` | double | the BTC/USD index |
| `open_interest` | float | in BTC |

Left out because they follow from these columns: the greeks, the vols of the
bid and of the ask, the mid. Left out as not needed: the day's statistics.
Only the options settled in bitcoin (`BTC-...`) are recorded, not the USDC
ones, nor the combination books.

**How a board is taken.** Deribit's one-request summary of all the options
has no sizes. Subscribing to a contract's ticker makes it send the current
state at once, so two subscriptions (500 channels each at most) give the
whole board, sizes included, in about a second; the connection is then
closed. A contract may answer a few seconds later than the others:
`ts` says when each was.

**Gaps.** A failed board is asked for again until 200 seconds after its
slot. A slot given up on is in the day's sidecar under `missing`, with the
error; one nobody tried is there too, as `recorder not running`, days without
any board included. `partial` lists the boards with fewer contracts than
Deribit listed. A restart within the 200 seconds, such as a deploy, loses
nothing.

## Trades

One row per trade, from `history.deribit.com`, the public archive: `trade_id`,
`ts`, the contract, `trade_seq` (its number within the contract), `price`,
`amount` (BTC), `is_buy` (the side of the aggressor), `iv`, `mark` and `index`
at the time of the trade, and when they apply `liquidation` (`M` maker, `T`
taker, `MT` both), `block_trade_id`, `combo_id`, `block_rfq_id`.

On 2026-12-22 the archive started at 2024-11-21 00:00:02 UTC, the same as
the day before: its start had not moved in a day. Whether it ever does is not
documented, so the start is read again each day (`archive_start` in
`state.json`), and a day that left the archive before it was read gets a
sidecar with `lost`. The first download ran on 2026-12-22, in about an hour
and ten minutes: 761 days, 9,551,472 trades, and not one number missing.

Days are read in order from the oldest one, then each day two hours after it
ends. `state.json` says where it is: stopped at any point, it goes on from
the day in hand. One request at a time, a second apart, and longer and longer
pauses after an error.

**Holes.** Deribit numbers the trades of each contract from 1 without a gap.
Each day is checked against that numbering, and against the last number
stored for the contract. Missing numbers are asked for one contract at a time
and added to the day they belong to (`repaired` in the sidecar); those the
archive does not have are listed under `missing`. What this cannot see: trades
missing at the very end of an expired contract's life, or before the first
number a contract shows after the archive's start (`older` counts those
numbers; it is only non-zero for contracts listed before the start).

## Size and retention

| | a day | a year | measured on |
|---|---|---|---|
| Boards, 964 contracts | about 3 MB once the day is packed; the open day is 8 MB at most | about 1.2 GB | the 15 boards from 19:00 to 20:10 UTC on 2026-12-22, packed together |
| Trades | 0.2 MB | 73 MB | the 365 days to 2026-12-21 |
| Trades already downloaded | | 184 MB | 2024-11-21 to 2026-12-21 |

The boards' figure is an extrapolation from an hour of a quiet evening: one
board alone takes 28 kB, and the same contract next to itself five minutes
earlier compresses to less than half. `microstructure.deribit_files` has the
size of every packed day.

- **Boards** are kept; above `DERIBIT_BOARDS_MAX_GB` (5) the oldest days go
  and their sidecars stay. They cannot be had again.
- **Trades** are kept; the download stops at `DERIBIT_TRADES_MAX_GB` (2) and
  the trades are then reported late (below).

## Monitoring

- The service answers `/health/boards` (503 when no board was taken for 15
  minutes) and `/health/trades` (503 when a finished day is more than 12
  hours late, or the first download has not moved for an hour). Docker's
  healthcheck reads both: `docker compose ps deribit`.
- quant-platform probes the two addresses, `http://deribit-recorder:8080/...`
  on the `dataplatform` network, and its Grafana sends the alert
  `qp-recorder-late` to ntfy like the others (HadrienT/quant-platform#26).
- `deribit-files`, every 30 minutes, describes each day in
  `microstructure.deribit_files` (size, rows, boards expected, taken, partial
  and missing, with the list), and its run fails when a recorder is late.
- `refdata.dataset_coverage` has `deribit-option-boards` and
  `deribit-option-trades`.

```sql
SELECT date, expected, taken, partial, missing, missing_detail
FROM microstructure.deribit_files WHERE dataset = 'boards' ORDER BY date DESC;
```

```python
import pyarrow.parquet as pq
pq.read_table("data/deribit/boards/btc/btc-2026-12-22.parquet").to_pandas()
```

## Licence

Deribit's Terms of Service, article 4.6 (read on 2026-12-22,
`statics.deribit.com/files/TermsofServiceDeribit.pdf`): "The use of Market
Data and/or Derived Data is for personal use only. You are not allowed to
aggregate, resell, publish, forward or in any other way process Market Data
and/or Derived Data (except for personal use) without explicit approval from
us." So, as for the other sources ([sources.md](sources.md#terms-of-use)):
used here, and **neither the data nor what is derived from it leaves the
machine** without Deribit's approval. That includes a public page or
repository showing results computed from it.

## Eurex delayed trades: looked at, not collected

Deutsche Börse publishes Eurex's trades 15 minutes late, in files kept until
midnight of the next business day
([Delayed data](https://www.mds.deutsche-boerse.com/mds-en/real-time-data/Delayed-data)).
Dividend futures and options and the Euro Stoxx 50 options were wanted. Read
on 2026-12-22:

- The Terms of Use shown before the files grant "a non-exclusive,
  non-transferable and non-sublicensable right with respect to the Delayed
  Data free of charge", "only granted free of charge if the Delayed Data User
  does not commercialize the Delayed Data". They say nothing of downloading by
  a program, nor of keeping the data.
- The `robots.txt` of the server that holds the files
  (`mfs.deutsche-boerse.com`) says `User-agent: *`, `Disallow: /`.

Personal, non-commercial use is allowed; automated download is not clearly
allowed. So nothing is collected, and no file was downloaded to measure a day. To
collect it, ask `data.services@deutsche-boerse.com` whether a daily automated
download, kept for personal research, is within these terms.
