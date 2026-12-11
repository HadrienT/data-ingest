# Reference data

The schema `refdata` holds what quant-trading reads before trading and never
builds itself (its ADR-011): the exchange calendars, the listed contracts and
their products, and how far every dataset goes. quant-trading reads it
through a read-only role, `refdata_reader`.

| Table | Source | Schedule |
|---|---|---|
| `refdata.exchange_sessions`, `refdata.calendar_coverage` | `exchange-calendars` | `30 5 * * 1` |
| `refdata.products` | `derivative-products` | `0 5 * * 1` |
| `refdata.contracts` | `derivative-contracts` | after `options-chain-snapshot` |
| `refdata.dataset_coverage` | `dataset-coverage` | `50 * * * *` |

## Exchange calendars

`exchange_sessions (exchange, day, open_at, close_at, early_close)`: one row
per exchange and per **open** day, times in UTC. `calendar_coverage (exchange,
first_day, last_day, updated_at)`: the days the calendar answers for. A day in
the coverage without a session is closed; a day outside it is unknown, and
quant-trading fails closed on both.

Exchanges, named as quant-trading names them: `NYSE`, `NASDAQ`, `CBOE` (the
index options' regular session, 08:30-15:15 Chicago), `CME` (the equity index
futures, 17:00 Chicago the evening before to 16:00: `day` is the trading
date). From 2000 to a year ahead, from `pandas_market_calendars` (MIT).

What can be wrong: a closure decided after the library's release (NYSE closed
on 9 January 2025 for a national day of mourning) is missing until the library
is upgraded, so a day ahead can read open when it will not be; the library
has CME closed that day, where it traded an abbreviated session.

## Products and contracts

`products`: one row per trading class and per version of its terms
(`valid_from`, `valid_to`, NULL while current): multiplier, minimum tick and,
for options, the tick above a price (`tick_threshold`, `tick_above`),
exercise style, settlement type and time (`am`: the Special Opening
Quotation of the expiry day; `pm`: the official close), the exchange's time
zone, the deliverable. ES, MES, NQ, MNQ, RTY, M2K futures; SPX, SPXW, XSP
options; the equity and ETF options of `options-chain-snapshot`. The values
and where they come from are in `src/data_ingest/sources/_derivatives.py`;
they are tested against the exchanges' specifications.

`contracts`: one row per contract and per version, keyed by quant-trading's
own `Contract.key` (`FUT:CME:MES:USD:20270319`,
`OPT:CBOE:SPXW:USD:20261218:C:6000`, `OPT:SMART:AAPL:USD:20270115:P:252.5`),
with the product's terms, the expiry, the last trading day (the session
before the expiry for the AM-settled SPX root), right, strike, the OSI symbol
(`SPXW  261218C06000000`, IBKR's `localSymbol`) and `origin`:

- `chain`: an option seen in a stored chain, `valid_from` the first snapshot
  that showed it. A strike listed during a session appears after the
  evening's snapshot. A root whose terms are not known (an adjusted AAPL1,
  SPXO) is left out.
- `listing-rule`: a quarterly future, expiring the third Friday or the NYSE
  session before it; `valid_from` a year before the expiry, not the day CME
  listed it.

`valid_to` is the expiry. **No two versions of a contract, or of a product,
can be valid on the same day**: an exclusion constraint on the key and
`[valid_from, valid_to]` (extension `btree_gist`).

**`con_id` is NULL.** IBKR's contract id comes from IBKR's contract details,
which needs an IBKR session. Undecided: a data-ingest source with a read-only
IBKR session (recommended, since data-ingest owns ingestion), or quant-trading
publishing what it reads. Either fills the column; `derivative-contracts`
only inserts contracts it has not stored, so it never overwrites it.

**OCC adjustments** (split, spin-off, special dividend) change the
deliverable, the root (AAPL1) and so the key (`x<multiplier>`). Designed as a
new version: the old key's row closed by `valid_to` the day before the
adjustment, the new key's row from that day, `adjusted_from` naming the old
key. Nothing reads OCC's adjustment memos yet; until then an adjusted
contract is missing, not wrong.

## Dataset coverage

`dataset_coverage (dataset, last_day, source, table_name, date_column,
filter, computed_at)`: the last day stored of every dataset, recomputed
hourly from the tables. quant-trading reads `dataset, last_day` and stops the
day when a dataset it needs does not cover the previous session.

Every source is a dataset named after it, dated by its `catch_up_on` column or
a primary-key column named `date`; a source with neither has none. A source
declares others, slices of its table, with `coverage`:

```python
coverage = (Dataset("cme_settlements_es", where=(("root", "ES"),)),)
```

`coverage = ()` opts out (the calendars and contracts, dated a year ahead or
by validity). `last_day` is NULL while the table does not exist.

## Read-only access

```bash
docker exec -i data-ingest-postgres \
  psql -U dataingest -d dataingest -v ON_ERROR_STOP=1 < scripts/refdata_roles.sql
```

creates the group `refdata_reader` (NOLOGIN, SELECT on every present and
future table of `refdata`), once, as the role the sources write with. The
login quant-trading uses is created out of band, so its password is never in
a file:

```sql
CREATE ROLE quant_trading LOGIN PASSWORD '...' IN ROLE refdata_reader;
```
