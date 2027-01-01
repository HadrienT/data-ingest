# data-ingest

Scheduled ingestion of financial and economic data into a self-hosted Postgres.

**[How it works: interactive map](https://hadrient.github.io/atlas-pages/data-ingest/)**

[![CI](https://github.com/HadrienT/data-ingest/actions/workflows/ci.yml/badge.svg)](https://github.com/HadrienT/data-ingest/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![Airflow](https://img.shields.io/badge/Airflow-LocalExecutor-017CEE?logo=apacheairflow&logoColor=white)

Each dataset is a **source**: a small class declaring the table it fills, how
its rows relate to rows already stored, and when it should run. The engine does
the rest: DDL, staging, writing, scheduling and the command line. Adding a
dataset is a new file in `src/data_ingest/sources/`, not a change to the engine.

It feeds [quant-modeling](https://github.com/HadrienT/quant-modeling),
[quant-backtest](https://github.com/HadrienT/quant-backtest) and
[quant-microstructure](https://github.com/HadrienT/quant-microstructure). It
grew out of a single hardcoded S&P 500 pipeline on Google Cloud, which is now
one source among 51.

## What it collects

| Domain | Data | Origin |
|---|---|---|
| US equities | Daily prices, raw prices with dividends and splits kept apart, S&P 500 membership since 1996, why members stopped trading, and their sector at the time | Yahoo Finance, SEC EDGAR, Wikipedia |
| International equities | CAC 40, DAX, FTSE 100 and Nikkei 225: constituents and indices since 2000 | Yahoo Finance |
| Options | Daily chain snapshots on liquid names and SPX/XSP, dividend yields; implied vols, forwards and discounts computed from them; end-of-day chain history of SPX, XSP, SPY, QQQ and IWM since 2008, and ThetaData's end-of-day chains of them and of MSFT every session | Yahoo Finance, ThetaData, OptionsDX, a GitHub mirror of `options-dataset-hist` |
| Rates and macro | Treasury curve, SOFR, VIX, credit spreads by rating; EUR, GBP, CHF and JPY rates and government curves | FRED, ECB, Bank of England, SNB, Bank of Japan, Japan MoF |
| US Treasuries | Daily prices of every bill, note, bond, TIPS and floating-rate note since 2008, and the terms and results of their auctions since 1979 (run by hand) | TreasuryDirect |
| Traded derivatives | Swaptions, par swap curves, FX options | DTCC public dissemination |
| Index futures | Daily settlement per contract of the E-mini and Micro S&P 500, Nasdaq-100, Russell 2000; final settlement values of index futures and options; levels of Cboe's PutWrite and BuyWrite indices | Yahoo Finance, Cboe |
| FX and commodities | ECB reference rates since 1999, USD pairs, commodity prices | ECB, FRED, Yahoo Finance |
| Fundamentals | About 80 XBRL concepts from every 10-K and 10-Q, filing index; named items (book equity, revenue, gross profit, debt...) read at their filing date, for every S&P 500 member since 2009, and their coverage of the index per year | SEC EDGAR |
| Credit | One-year default rates per rating category; single-name CDS trades | ESMA CEREP, DTCC public dissemination |
| Factors | Fama-French three and five factors, momentum; q5 factors of Hou, Xue and Zhang; Betting Against Beta and time-series momentum rebuilt from their papers | Kenneth French data library, global-q.org; computed here |
| Crypto | Daily bars of BTC/USD and ETH/USD since 2011 and 2017 | Bitstamp |
| Microstructure | Catalogue of captured order book files, one-minute bars, daily quoted and effective spreads | This repository's capture |
| Crypto options | Deribit's bitcoin option board every five minutes and every trade since November 2024, in Parquet files, with their catalogue | Deribit |
| Reference data | Exchange calendars, index futures and option contracts with their terms, the last day of every dataset | pandas_market_calendars, exchange specifications, the stored chains |

[`docs/sources.md`](docs/sources.md) lists every source with its table and
schedule, and what a consumer must know about each one.

```bash
ingest list                  # what exists
ingest run sp500-prices      # routine run over the source's lookback window
ingest run fred-macro --full # backfill the whole history
ingest run dtcc-swap-rates --since 2025-06-02 --until 2025-06-13 --dry-run
                             # what a run would change, writing nothing
ingest run --all             # every source; one failure does not stop the rest
ingest status                # rows and date range per source
```

`ingest status` reads no large table whole. A source that is one slice of a
shared table (each loader of `options.chain_history`, by its `source`
column) is shown for that slice. Rows are counted below 5 million (planner's
estimate), shown as `~N (rows estimated)` above, and taken from the load
registry where the source keeps one (`options.chain_history_loads`). On a
large table the date range is read only through an index (MIN/MAX on the
leading columns); otherwise it shows `? -> ?`.

## Write modes

The mode is the interesting part of a source's declaration, because different
data changes in different ways.

| Mode | Meaning | Example |
|---|---|---|
| `upsert` | A key has one truth; a later fetch replaces an earlier one | A close that gets corrected |
| `versioned` | Values are revised, and earlier vintages are kept | Macro series |
| `append` | Immutable events, never restated | |
| `snapshot` | A group of rows is captured whole; a later fetch replaces the group | An option chain, one ticker on one day |

`versioned` is what makes a backtest honest. An unemployment rate published in
January is routinely restated in February, and overwriting it destroys the
ability to ask what was knowable on a given day. The engine adds an
`observed_at` column to the key, writes a new row **only when a value actually
changes**, and exposes the current vintage through a `<table>_latest` view.

## Adding a source

```python
class MySource(Source):
    name = "my-source"
    description = "What it fetches"
    write_mode = WriteMode.UPSERT
    schedule = "0 20 * * 1-5"
    lookback_days = 5

    table = TableSpec(
        schema="prices",
        name="my_table",
        columns=(
            Column("date", "DATE", nullable=False),
            Column("instrument", "TEXT", nullable=False),
            Column("value", "DOUBLE PRECISION"),
        ),
        primary_key=("date", "instrument"),
        indexes=(("instrument", "date"),),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        ...  # return a frame with the declared columns
```

Drop it in `src/data_ingest/sources/`. The registry finds it by import, and
Airflow generates its DAG on the next scan; it starts paused. Sources that
read the same upstream can share a `batch`: one DAG runs them together, in one
process, so the shared download is made once (see `docs/sources.md`). `schema` is the
domain the data belongs to (`prices`, `macro`, `fundamentals`, `documents`, `refdata`), so
related sources sit together in one database and can still be joined across
domains.

## Order book capture

One service is not a scheduled run. `ingest capture` keeps a connection open to
Bitstamp's public order-by-order feed and records every order created, changed
and deleted into daily binary files, for `quant-microstructure` to replay. The
stream is checked as it is recorded, and `ingest capture-verify` replays a day
and compares it with the exchange's own snapshots. Format, quality checks and
retention are in [`docs/order-book-capture.md`](docs/order-book-capture.md).

`ingest paper-maker` is optional: it runs the market maker of
`quant-microstructure` on those files as they are written, on paper, and stores
its account every minute ([`docs/paper-maker.md`](docs/paper-maker.md)).

## Deribit recorder

A second service, `ingest deribit-record`, records Deribit's bitcoin options
into Parquet files: the whole board every five minutes, and every trade. Its
gaps are recorded with it. Columns, checks, size and licence are in
[`docs/deribit.md`](docs/deribit.md).

## Running it

Requirements: Docker with the Compose plugin; Python 3.11 to run the tests
outside a container.

```bash
cp .env.example .env
$EDITOR .env    # PGPASSWORD, FRED_API_KEY, and the Airflow secrets (see the
                 # generation commands next to each one in .env.example)

docker compose up -d postgres
docker compose run --rm ingest run sp500-prices --full   # first backfill

# once, BEFORE the first `up`: Airflow runs as AIRFLOW_UID and writes into
# these bind mounts; left to Docker they are created root-owned, and the
# dag-processor crash-loops on "No such file or directory" for its logs.
mkdir -p airflow/logs airflow/plugins airflow/config
docker compose up -d airflow-init   # once: migrates Airflow's metadata DB
docker compose up -d                # scheduler, api-server, dag-processor, triggerer

# the order book capture: its directory must exist and be yours first, for
# the same reason (it runs as CAPTURE_UID)
mkdir -p data/capture
docker compose up -d capture

# the Deribit recorder, likewise
mkdir -p data/deribit
docker compose up -d deribit
```

The Airflow UI is at `http://127.0.0.1:8080` (login: `AIRFLOW_ADMIN_USER` /
`AIRFLOW_ADMIN_PASSWORD` from `.env`). DAGs start paused; unpause the ones you
want to run on their schedule. Everything binds to `127.0.0.1`.

Scheduling, automatic deployment and rollback are in
[`docs/operations.md`](docs/operations.md).

The option history is moving from Postgres to Parquet files, one setting at a
time (`OPTION_STORE`): [`docs/option-parquet.md`](docs/option-parquet.md).

## Tests

```bash
pip install -e ".[dev]"
pytest -m "not network"    # unit tests plus integration, no upstream API needed
pytest                     # adds the live yfinance, FRED and Bitstamp tests
```

Tests marked `postgres` skip themselves when no database is reachable. Tests
marked `network` call live upstream APIs and are excluded in CI.

## A note on verification

When the price history was migrated out of BigQuery, the row count matched the
source exactly (4,150,962) while the data was still wrong: a million values
that were NULL upstream had been written as IEEE NaN, which a count cannot see
but which turns every later `SUM` and `AVG` into NaN. Aggregates, null counts
and bounds are compared, not just row counts.
`scripts/migrate_from_quant_dev.py` refuses to declare success on anything less.

## License

The author's own code is under the [MIT licence](LICENSE). The licence covers that code only, and the author
claims no right over anything else found here:

- **Data**: the market data this code collects, the lists of index members and companies in this repository, and the
  figures computed from them are not under the MIT licence. They belong to their providers or owners, whose terms apply.
- **Papers, books and regulatory texts** cited, quoted or indexed belong to their authors and publishers.
- **Names and trademarks** belong to their owners.
- **Third-party software** keeps its own licence.
