# Order book capture

`ingest capture` records Bitstamp's public order-by-order feed: every order
created, changed and deleted, with its id. No account, no key. It is the one
long-running service of this repository (the `capture` service of
`docker-compose.yml`), and it writes files, not rows: the consumer,
`quant-microstructure`, replays a whole day in order, which a file does
without a query (its ADR-015).

**One pair** is recorded, BTC/USD. The service takes several
(`CAPTURE_PAIRS` in `.env`, comma-separated, each in its own files), and a
second one was looked for on 12 October 2026, to have one pair whose spread is
pinned to the tick and one whose tick is no constraint:

| | BTC/USD | NEAR/USD |
|---|---|---|
| tick | 0.01 on a price of 83,400 | 0.00001 on a price of 5.84 |
| spread, median | 1 tick | 427 ticks |
| time spent at a spread of one tick | 98.5 % | never |
| orders resting at each best price | 5.6 | 1.0 |
| events a second | 135 | 14 |
| trades a minute | 26 | 0.1 |

BTC/USD is the first kind: orders queue at the best price and the place in
the queue is what matters. So are the other large pairs (ETH, SOL, XRP, DOGE),
at one tick 70 to 90 % of the time. The pairs of the second kind, like
NEAR/USD, hardly trade: a book without trades is not worth recording yet. To
be added the day a study needs it; what was not recorded cannot be had later.

XRP/USD was tried and put aside: in twenty minutes its recorded book differed
once from the exchange's (one order, by its quantity), and messages about
orders the recorder did not know were counted, which did not happen on the
six other pairs tried. Something in its messages is not read correctly yet.

```
data/capture/bitstamp/btcusd/btcusd-2026-10-12.qmev            the events, while the day is open
data/capture/bitstamp/btcusd/btcusd-2026-10-11.qmev.xz         the same, once the day is over
data/capture/bitstamp/btcusd/btcusd-2026-10-12.json            the sidecar
data/capture/bitstamp/btcusd/btcusd-2026-10-12.checkpoints.gz  the exchange's snapshots
```

**The events** are in the format of `quant-microstructure`
(`feed/event_file.hpp`): an 8-byte header, then 50-byte little-endian records
— exchange time, receive time, sequence number, order id, price, quantity,
type (Add, Cancel, Trade, Clear) and side. Prices are whole ticks, quantities
whole lots, times nanoseconds since the Unix epoch. One file per pair and per
UTC day; each starts with a Clear and the whole book, so a day replays on its
own, and numbers its events from 1.

**The sidecar** says what version 1 of the format cannot: that the stream is
order by order, the tick and the lot, and how the day went (events, time
range, holes, reconnections, time without data, defects, latency). A day
nobody recorded has a sidecar too, written when the recording resumes, and no
events.

**How a Bitstamp message becomes an event** was read off the feed and is
written at the top of `capture/bitstamp.py`. The one thing that is not
obvious: an order that trades on arrival is announced as created, then deleted
at the price it traded at. It never rested, so it gives no event of its own;
the Trade is the fill of the resting order it hit, signed by the aggressor.

**Quality.** Three checks run while recording, and each failure leaves a hole
in the numbering of the file (one number skipped), followed by a Clear and a
fresh book, as `quant-microstructure` expects:

- every message names the one before it: a mismatch is a lost message;
- every ten minutes the book is compared with the one the exchange publishes,
  and that snapshot is kept as a checkpoint;
- the connection dropping, or going silent for 30 seconds.

A crossed book and messages about orders the recorder never saw are counted
in the sidecar, and so is the time the recording says nothing about, whatever
the reason (below). Both clocks are kept on every event; Bitstamp's is cut to
the millisecond.

```bash
ingest capture                                    # record BTC/USD until stopped
ingest capture-verify data/capture/bitstamp/btcusd/btcusd-2026-10-11.qmev.xz
ingest capture-verify --save data/capture/bitstamp/btcusd/*.qmev.xz    # fill the count old sidecars lack
```

`capture-verify` replays a day, compressed or not, the way
`quant-microstructure` will, with a book that refuses an invalid event, and
compares it at each checkpoint with what the exchange published: every order,
its side, price and quantity. Since the exchange's times are cut to the
millisecond, the orders touched in the millisecond of a snapshot are left out
of that comparison.

**Time without data.** `seconds_without_data`, in the sidecar and in
`microstructure.capture_files`, is how long of the 24 hours of a UTC day the
book is not known from its file:

- from midnight to the first book, unless the book was carried over midnight;
- from the last event before a hole to the fresh book after it, whatever made
  the hole: a lost message, a connection that drops, a snapshot refused, the
  service or the server being off;
- from the last event to the end of the day, or to now while the day is open,
  so that a silence is counted while it lasts, and in each of the days it
  spans.

There is no threshold, and an ordinary day without a hole counts a few hundredths of a
second (its last event is not at midnight sharp). Seconds without a message do
not count when no message was missed: the book did not move. The clock is the
exchange's, so a recorder that runs minutes late at midnight does not hide it.
The code and the reasons are in `capture/outage.py`.

Nothing that counts can stop the recording or make it wait. After a restart the
file of the day is gone over again in a thread, while the new events are
written (about a second for 1.7 GB in the page cache, more from a cold disk);
the count is NULL until then, and stays so if the file cannot be read. The days
left open by a stop, and those nobody recorded, are closed the same way by the
housekeeping: for the former that drops a record cut short at the end of the
file, and the zeros a power cut can leave there, as resuming it would (#126: a
sequence number is never 0), with the record the zeros start in. A day already
closed whose plain file does not hold the events its sidecar counts is closed
again, before it is compressed. A failure is a warning in the service's log.

While the service is down nobody writes the sidecar: the catalogue adds the
time since then once it is more than a minute old. A day recorded before the
count existed has none: it is NULL, unknown, not zero. `ingest capture-verify`
computes it from the file, and `--save` writes it into a sidecar that lacks it.

On the 14 days that were on disk on 23 December 2026:

| day | seconds without data | why |
|---|---|---|
| 9, 12, 13, 16, 17, 18 December | 0.02 to 0.03 | |
| 10 | 328.3 | short of memory, the recorder was 5 min 28 s late at midnight; the events it had yet to read went to the file of the 11th, and were lost with it |
| 11 | 377.9 | 376 s from midnight: the server stopped (last line of its journal at 00:03:22) and started again at 00:05:50; the events written since midnight were lost |
| 14 | 3.1 | a reconnection |
| 15 | 158.9 | 15 holes of 2 to 20 s |
| **19** | **12,657.4** | **3 h 30 min 21 s from 07:48:50, and five restarts of 7 to 8 s** |
| 20 | 8.9 | a restart |
| 21 | 31.5 | a reconnection, two restarts of 14 and 15 s |
| 22 | 55.8 | four restarts of 10 to 19 s |

**19 December** (#119): the server was off. Its journal has "Power key pressed
short", "Powering off..." at 07:48:50 UTC, and the next boot at 11:18:51. The
30-second silence check could not see it: nothing was running. The service had
stopped properly and resumed the file of the day, which leaves one more hole in
`gaps` and nothing in `disconnections` (counted by a session that loses its
connection), as a deploy does.

**Compression.** The open day is a plain file: it is appended to and can be
read at any offset. Once the day is over the service compresses it with xz,
which makes it about four times smaller; `xz -d` gives back the file
`quant-microstructure` reads, byte for byte. xz rather than zstd or gzip: it
is the smallest of the three on these files (4.3 times against 3.8 and 3.1 on
twenty minutes of BTC/USD) and Python reads it without a dependency. The plain
file goes once the copy is on the disk, not only written: a power cut leaves
one or the other (#137).

**Retention** is two weeks: `CAPTURE_MAX_DAYS` in `.env` (14 by default,
decided on 2026-12-15, #18; 0 keeps every day). The events and the
checkpoints of a day more than 14 days before today are removed, whatever the
pair. `CAPTURE_MAX_GB` (40 by default; 0 for no limit) stays as a guard: when
the directory weighs more, the oldest days go too, until it fits. The day being recorded is never touched. The sidecar
of a removed day stays, and so do its rows in Postgres: what was computed
from a file outlives it. A day that is gone cannot be had again, Bitstamp
does not serve the history of its orders.

Compressing writes a second file beside the first, so it fails on a full disk.
Each round, every ten minutes, removes the days past the retention first, then
compresses, then applies the budget, whatever could not be compressed: such a
day stays a plain file, a warning in the log, and is tried again at the next
round (#127). A day whose sidecar could not be completed waits as well:
compressed, it could not be any more. A disk that something else fills, with the recordings within
both limits, is not emptied by the capture.

**Volume**, measured on the 64 full days of 12 October to 14 December 2026
(`microstructure.capture_files`): BTC/USD's activity doubled over the
period. From 4 November on, a day held 28.6 million events on average (47
million at most), and weighed 0.33 GB once compressed (0.55 GB at most),
plus 14 MB of checkpoints; the open day is about 2.4 times its compressed
size. The first estimate, from twenty minutes of a quiet Monday morning, was
0.15 GB a day. Two weeks are thus about 5 GB, 8 on the busiest days seen,
well inside the 40 GB guard.

**Holes.** A message is sometimes missing from the feed: one of BTC/USD's was
lost twice in ten minutes on one connection while another connection, open at
the same time, received it. Each costs a fresh book in the file (0.5 MB for
BTC/USD). The rate is in the catalogue (`gaps`, `chain_breaks`), per day.

**Acceptance** (#18): the full day of 14 December 2026, 34.0 million events,
replayed by `capture-verify` with a book that refuses an invalid event, gives
the book the exchange published at each of its 143 checkpoints (every order,
side, price and quantity), with one hole (one number skipped, a reconnection),
no crossed book, and no time going backwards.

Measured on the full days:

| days | gaps a day | reconnections | broken chains | checkpoints that differ from the exchange's |
|---|---|---|---|---|
| 12 to 22 October (11) | 33.5 | 10 | 302 | 62 of 1,380 |
| 23 October to 3 November (12) | 8.1 | 4 | 0 | 90 of 1,724 |
| 4 November to 14 December (41) | 0.54 | 12 | 0 | 1 of 5,889 |

The early weeks were worse, for a reason not found: no change to the
capture's code falls on 23 October or 4 November, when the broken chains and
then most of the failed checkpoints stopped (the feed's side or the network
are what is left). Since 4 November a day has
one hole every other day on average, most of them a reconnection, and its
book matches the exchange's at every checkpoint but one in six thousand. No
crossed book was recorded. Messages about an order the recorder did not know,
or with an empty quantity (`unknown_order`, `empty_order` in the sidecar),
are about 170 a day, out of 28 million: counted, and left out of the book.

**Monitoring.** The service answers on port 8080 of its container, from the
sidecars:

- `/health/feed`: 503 when a pair has had no event for 3 minutes, as long as it
  lasts. Docker's healthcheck reads it: `docker compose ps capture`.
- `/health/day`: 503 when today lacks more than 5 minutes, from then until
  midnight UTC. It is what still says it after a server that was off, or a
  silence of the night, is over. A pair added during the day lacks its first
  hours, so it is 503 until midnight as well.

quant-platform can probe both, `http://order-book-capture:8080/health/...` on
the `dataplatform` network, with the tier `recorder` of its Deribit probes: its
Grafana then sends the alert `qp-recorder-late` to ntfy.

Without any probe, `capture-catalogue` fails while the feed is late (after
writing its rows), and Airflow shows a red run up to about 24 minutes after the
last event: 3 minutes to be late, up to 15 until the next run, and three
retries 2 minutes apart. A silence that ends before the last retry never turns a
run red; the count has it all the same. A capture stopped on purpose turns a run
red every quarter of an hour: pause the DAG meanwhile, or take the pair out of
`CAPTURE_PAIRS`. None of this can warn while the server itself is off.

**In Postgres**, computed from the files and never the reverse. The capture
itself does not touch the database, so it records through an outage; four
scheduled sources read its directory:

- `capture-catalogue`, every 15 minutes, keeps one row per pair and per day in
  `microstructure.capture_files`: where the events are (NULL once removed),
  their size, the time range, the events, the holes, the time without data,
  the checks.
- `microstructure-bars`, every hour, replays the day being recorded and the
  one before it into `microstructure.bars_1m`: per minute, the trades (open,
  high, low, close, volume split by the side of the aggressor, VWAP), the top
  of the book at the end of the minute, the spread averaged over the time the
  book was known, the orders added and cancelled, and the holes of the feed.
- `microstructure-costs`, once a day after midnight UTC, replays the day just
  over into `microstructure.daily_costs`: per pair and per day, the quoted
  spread (mean and median over time), the effective half-spread the
  aggressors paid over the mid, with the definitions of `quant-microstructure`
  (`measures/spread.hpp`), and the traded amount. Its
  `effective_half_spread_rel` is the proportional cost a backtest of the pair
  declares (data-ingest#21).
- `microstructure-calibration`, an hour later, replays the same day with the
  calibration of `quant-microstructure` (its ADR-016) into
  `microstructure.daily_calibration`: one row per parameter, for the day
  (`hour` = -1) and for each hour, with a 95 % interval. How the arrival rate
  of aggressive orders falls with the distance, volatility at several
  horizons, spread, order flow imbalance, price impact, and what the recording
  was like. It is what stays of a day once its events are removed. The
  library is built into the Airflow image at the commit pinned in
  `Dockerfile.airflow`; a day takes about a minute, one core and 100 MB.

`bars_1m` is a plain table, not a TimescaleDB hypertable. A pair is 1,440 rows
a day, half a million a year: the primary key `(venue, pair, ts)` serves that
without help, and the extension would mean another Postgres image for the
whole store. To be looked at again if the aggregates go below the second.

`CAPTURE_DIR` in `.env` is where the files go on the host (default
`./data/capture`, git-ignored); `quant-microstructure` reads them there.
