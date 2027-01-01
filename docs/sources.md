# Sources

Every dataset, its table, its write mode and its schedule, followed by what a
consumer needs to know about each one.

| Source | Table | Write mode | Schedule (cron, UTC unless said) |
|---|---|---|---|
| `sp500-prices` | `prices.sp500_daily` | upsert | `0 22 * * 1-5`, batch `us-daily` |
| `commodity-prices` | `prices.commodity_daily` | upsert | `30 23 * * 1-5` |
| `fred-macro` | `macro.fred_series` | versioned | `0 23 * * 1-5` |
| `fx-rates` | `fx.daily_rates` | upsert | `0 23 * * 1-5` |
| `options-chain-snapshot` | `options.chain_snapshot` | snapshot | `20 16 * * 1-5`, New York |
| `options-chain-iv` | `options.chain_iv` | snapshot | after its inputs (see below) |
| `dividend-yields` | `prices.dividend_yields` | upsert | `0 22 * * 1-5` |
| `intl-rates` | `macro.intl_rates` | upsert | `30 21 * * 1-5` |
| `equity-universe` | `prices.equity_universe` | upsert | `0 6 * * 1` |
| `intl-equity-prices` | `prices.intl_equity_daily` | upsert | `30 18 * * 1-5` |
| `ecb-fx` | `fx.ecb_reference_rates` | upsert | `0 16 * * 1-5` |
| `sec-fundamentals` | `fundamentals.sec_facts` | upsert | `0 5 * * 6` |
| `sec-filings` | `fundamentals.sec_filings` | upsert | `30 4 * * 6` |
| `sec-split-costs` | `fundamentals.sec_split_costs` | snapshot | after `sec-fundamentals` |
| `fundamentals-items` | `fundamentals.items` | snapshot | after `sec-fundamentals` and `sec-split-costs` |
| `fundamentals-item-coverage` | `fundamentals.item_coverage` | upsert | after `fundamentals-items` and `sp500-membership` |
| `dtcc-swaptions` | `rates.dtcc_swaptions` | upsert | `30 5 * * *` |
| `dtcc-swap-rates` | `rates.dtcc_swap_rates` | upsert | `35 5 * * *` |
| `dtcc-fx-options` | `fx.dtcc_options` | upsert | `40 5 * * *` |
| `dtcc-cds-trades` | `credit.dtcc_cds_trades` | upsert | `45 5 * * *` |
| `treasury-prices` | `rates.treasury_prices` | upsert | manual |
| `treasury-auctions` | `rates.treasury_auctions` | upsert | manual |
| `rating-default-rates` | `credit.rating_default_rates` | upsert | `0 7 2 * *` |
| `equity-raw-prices` | `prices.raw_daily` | upsert | `0 22 * * 1-5`, batch `us-daily` |
| `equity-dividends` | `prices.dividends` | upsert | `0 22 * * 1-5`, batch `us-daily` |
| `equity-splits` | `prices.splits` | upsert | `0 22 * * 1-5`, batch `us-daily` |
| `sp500-membership` | `prices.sp500_membership` | upsert | `10 6 * * 1` |
| `sp500-ciks` | `prices.sp500_ciks` | upsert | `15 6 * * 1` |
| `sp500-delistings` | `prices.sp500_delistings` | upsert | `0 6 * * 0` |
| `sp500-sectors` | `prices.sp500_sectors` | snapshot | `20 6 * * 1` |
| `french-factors` | `factors.french_daily` | versioned | `0 9 * * 6` |
| `q-factors` | `factors.q_factors` | versioned | `15 9 * * 6` |
| `bab-factor` | `factors.bab` | upsert | after `equity-raw-prices`, `equity-dividends`, `equity-splits`, `sp500-membership` and `fred-macro` |
| `tsmom-factor` | `factors.tsmom` | upsert | after `sp500-prices`, `ecb-fx` and `fred-macro` |
| `capture-catalogue` | `microstructure.capture_files` | upsert | `*/15 * * * *` |
| `microstructure-bars` | `microstructure.bars_1m` | upsert | `7 * * * *` |
| `microstructure-costs` | `microstructure.daily_costs` | upsert | `40 0 * * *` |
| `microstructure-calibration` | `microstructure.daily_calibration` | upsert | `20 1 * * *` |
| `deribit-files` | `microstructure.deribit_files` | upsert | `*/30 * * * *` |
| `crypto-daily` | `prices.crypto_daily` | upsert | `15 0 * * *` |
| `index-futures-daily` | `prices.index_futures_daily` | upsert | `0 7 * * 2-6`, New York |
| `final-settlements` | `refdata.final_settlements` | upsert | `30 22 * * 1-5` |
| `cboe-strategy-indices` | `prices.cboe_strategy_indices` | upsert | `35 22 * * 1-5` |
| `borrow-fees` | `prices.borrow_fees` | upsert | `5 9,18 * * 1-5`, New York |
| `exchange-calendars` | `refdata.exchange_sessions` | snapshot | `30 5 * * 1` |
| `derivative-products` | `refdata.products` | snapshot | `0 5 * * 1` |
| `derivative-contracts` | `refdata.contracts` | append | after `options-chain-snapshot` and `equity-splits` |
| `dataset-coverage` | `refdata.dataset_coverage` | upsert | `50 * * * *` |
| `options-chain-thetadata` | `options.chain_history` | snapshot | `30 6 * * 2-6`, New York |
| `chain-history-thetadata` | `options.chain_history` | snapshot | manual |
| `chain-history-optionsdx` | `options.chain_history` | snapshot | manual |
| `chain-history-github-mirror` | `options.chain_history` | snapshot | manual |
| `options-chain-history-iv` | `options.chain_history_iv` | snapshot | manual |

A **manual** source (`schedule = None`) has no Airflow DAG: it is run by hand
with `ingest run <source>`. The `chain-history-*` loaders are, because they read
files on the host that the Airflow containers do not mount;
`options-chain-history-iv` is, because it takes hours; the two `treasury-*`
sources are, because reading their site every day has not been decided
([below](#treasury-prices-and-auctions)).

The four `refdata` sources, the reference data quant-trading reads (calendars,
contracts, dataset coverage), are described in [refdata.md](refdata.md).

## Terms of use

The data is stored for personal, internal use: research, backtests and a
paper trading account on this machine. Several upstreams allow no more:
Yahoo Finance's terms are for personal use, Cboe's index files may be read
but not redistributed, and Nasdaq keeps its copyright on the series FRED
republishes (`NASDAQXQO`). Decided on 2026-12-11 (#44): these sources are
used on that basis, and **their values do not leave the machine**, not in a
public repository, an export, a public page or an online demo. A consumer
that would publish them needs a licensed source first.

Interactive Brokers publishes its short stock files with a download link and no
terms of their own that we found (page read on 2026-12-27): the fees are used on
the same basis, internally, and not redistributed.

Kenneth French's data library allows use and forbids redistribution "in any
form". The q-factor library (global-q.org) states no terms and no licence
at all; its factors are kept on the same basis as French's: personal
research use, never redistributed.

Deribit's terms allow its market data, and what is derived from it, "for
personal use only" ([deribit.md](deribit.md#licence)): recorded and studied
here, never published. Eurex's delayed trades are not collected, because
their automated download is not clearly allowed
([deribit.md](deribit.md#eurex-delayed-trades-looked-at-not-collected)).

The GICS sectors of `prices.sp500_sectors` come from English Wikipedia, whose
text is under CC BY-SA 4.0, and GICS is the property of MSCI and S&P Dow Jones
Indices, who license their own files. **Their file is therefore not in this
repository**: it is built on the server, in `REFERENCE_DIR`
(`data/reference/sp500_gics_sectors.csv`, ignored by git), and the table is
for internal use like the rest. The SIC codes are the SEC's, in the public domain. French's
industry definitions are downloaded by the refresh script and not committed.

**The recorded BTC/USD book (Bitstamp).** Decided by the maintainer on 2026-12-31
(#167), for a public page of quant-modeling:

| What | Public? |
|---|---|
| (a) Results computed from it: the account of the paper market maker, markouts, fitted curves and daily measures | Yes |
| (b) One-minute bars (`microstructure.bars_1m`), and any price of the market | No, for now |
| (c) The live book | No, for now |

The API page (read on 2026-12-31, § "Commercial Use of Bitstamp's Exchange Data")
covers commercial use, under an agreement to sign. The terms of use and legal pages
could not be read by a program: (b) and (c) wait until they are read. The recorded
files stay on the server.

Some upstreams may not be read by a program at all. OCC's website terms
forbid "any automated system, including robots, spiders, or offline readers"
(Terms and Conditions, clause (p)), so its Information Memos, which announce
the option adjustments, are read by hand and copied into
`_derivatives.OCC_MEMOS`, not fetched ([refdata.md](refdata.md#occ-adjustments-49)).

`fred-macro`'s default series cover the Treasury CMT par-yield curve
(1M → 30Y), T-Bill discount rates, SOFR/Fed Funds, VIX, Moody's Aaa/Baa
yields and the ICE BofA credit OAS — aggregate, by rating (AAA → CCC) and, for
investment grade, by maturity bucket (1-3Y → 15Y+), the only free credit term
structure (ICE lets FRED serve three years of history) —
between the par yields and the T-Bills it carries everything
`bootstrap_curve()` (quant-modeling) needs to build a discount curve.
`commodity-prices` and `fx-rates` share their download/fetch mechanics with
`sp500-prices` and `fred-macro` respectively (`_yfinance_common.py`,
`_fred_common.py` — leading underscore so the registry does not mistake them
for sources of their own). The yfinance price sources store Yahoo's "Close":
restated for splits, **not adjusted for dividends**, and no row at all for a
day without a quote.

**One download for four sources.** `sp500-prices`, `equity-raw-prices`,
`equity-dividends` and `equity-splits` read the same Yahoo bars. They form
the batch `us-daily` (`Source.batch`): one Airflow DAG, `ingest_us_daily`,
whose one task runs the four in one process, from one download a day of the
union of their universes, 30 days back with the dividends and splits
(`_yahoo_daily.py`). Each source still writes its own table and publishes
its own Asset. The task runs all four even when one fails, then fails.

**Crypto pairs.** `crypto-daily` stores Bitstamp's daily bars of
`CRYPTO_PAIRS` (BTC/USD since August 2011 and ETH/USD since August 2017 by
default) in a table of their own, `prices.crypto_daily`: a pair trades seven
days a week, and its weekend rows would sit next to stocks that have none in
`prices.raw_daily`. A day is a UTC day, 00:00 to 24:00, so "the next close"
of a backtest is the next day's at midnight UTC, weekends included. The day
in progress is never stored, and neither is a day without a trade (Bitstamp
fills one with the previous close and a volume of zero). What a day of trading
the pair cost, measured on the recorded book, is in
`microstructure.daily_costs` (`microstructure-costs`, see
`docs/order-book-capture.md`).

**Fewer requests to Yahoo.** Every yfinance source retries through one
helper (`retry` in `_yfinance_common.py`). A download asks again, after a
pause, for the tickers a rate limit left empty inside an otherwise
successful request; the run's log names those still missing.

`options-chain-snapshot` is different from the other yfinance sources in one
important way: yfinance only ever exposes the *current* option chain, never a
past one, so `--full` and `--since` cannot backfill anything — every run just
fetches today's chain. Running it daily is what builds a history at all; a
calibration that wants a past day's surface reads that day's stored rows back
rather than asking yfinance, which no longer has them. Its ticker universe is
a small fixed list of liquid, options-heavy names (broad ETFs and mega-caps)
plus the European index options on the S&P 500, `^SPX` and `^XSP`, not the
full `sp500-prices` universe — see the source file for why — and is
overridable with `OPTIONS_CHAIN_TICKERS`.

The table is the **raw** chain. Its `implied_volatility` is Yahoo's, backed
out at r = q = 0: no consumer should read it as a vol. Each quote also keeps
its contract:

- `root`, parsed from the contract symbol: the ticker for an equity, and for
  the index options `SPX` (AM-settled monthlies), `SPXW` (PM-settled) or
  `XSP`. SPX and SPXW share expiry dates with settlement times a session
  apart, so the root is part of the primary key, `(date, ticker, expiry,
  root, option_type, strike)`. Chains stored before the contract was
  kept (WP 31 L1) carry `root = ticker`, which is what their contracts' roots were.
- `contract_symbol`, the OCC symbol, and `last_trade_date`, when the contract
  last traded: a bid/ask that has not moved since an old last trade is a stale
  quote. Both are NULL on those earlier chains.

The strike coverage yfinance gives on SPX, XSP and SPY is measured in
[option-coverage.md](option-coverage.md).

Each stored (ticker, date) is **exactly one fetch**: a run's rows for a ticker
replace everything stored for that ticker on that day, in one transaction, so
a same-day re-run never mixes its quotes with an earlier run's. The cost is
accepted on purpose: when Yahoo fails on some expiries, the stored chain lacks
them (the run logs `snapshot is partial`) rather than filling the gap with
older quotes. A ticker the run returns nothing for keeps its earlier snapshot.

Next to the chain, `options.chain_snapshot_loads` is its load registry, so a
consumer can tell whether a snapshot changed by reading one indexed row
instead of the whole chain:

| Column | Type | |
|---|---|---|
| `ticker` | TEXT | primary key |
| `date` | DATE | primary key, the snapshot's `date` |
| `loaded_at` | TIMESTAMPTZ | time of the transaction that last wrote this (ticker, date) |
| `row_count` | INTEGER | rows of this (ticker, date) in `options.chain_snapshot` |
| `checksum` | TEXT | md5 of those rows, see below |

Guarantees to consumers:

- **One row per stored (ticker, date)**: every snapshot in
  `options.chain_snapshot` has its registry row, including those stored
  before the registry existed (filled when it was created).
- **Same transaction as the chain**: a write that touches a (ticker, date)
  updates its registry row before committing, so a reader never sees a new
  registry row with old quotes or the reverse. A failed write rolls back both.
- **Computed from the stored rows** by Postgres, not from what the run
  fetched: `row_count` and `checksum` describe exactly what a reader gets.
- `loaded_at` moves on every write of the (ticker, date), even an identical
  one; `checksum` changes only when the stored rows do. Compare checksums to
  detect a change.

The checksum is reproducible from the table, with `extra_float_digits = 1`
(the Postgres default), `DateStyle = 'ISO, MDY'` and `TimeZone = 'UTC'`. It
changed definition when the contract columns were added: the run that added
them recomputed every registry row, so a checksum compared across that date
differs without the quotes having changed.

```sql
SET TimeZone = 'UTC';
SELECT md5(string_agg(
         ROW(expiry, root, option_type, strike, contract_symbol, last_trade_date,
             bid, ask, last_price, volume, open_interest, implied_volatility)::text,
         '|' ORDER BY expiry, root COLLATE "C", option_type COLLATE "C", strike))
FROM options.chain_snapshot
WHERE ticker = 'SPY' AND date = '2026-11-18';
```

### Treasury prices and auctions

`treasury-prices` stores the reference price of every US Treasury security on
each day since 30 May 2008; `treasury-auctions` stores what each one is and
when it was sold. What a consumer must know is in the two modules'
docstrings. In short:

- Prices are per 100 of face value, without accrued interest. `end_of_day` is
  for settlement the next business day, `buy` and `sell` for the same day.
  They are the prices the Treasury uses for its federal accounts, not trades.
- `end_of_day` of the last day is NULL until the site has it, on a later day.
- From May to the end of August 2008, `security_type`, `coupon` and
  `maturity` are NULL: join `rates.treasury_auctions` on `cusip`. It has no
  bills: those months' bills have prices and nothing else.
- `coupon` and `high_yield` are in percent a year.
- The latest security of a maturity is found with `term`, not only
  `original_term`: an old 5-Year can be sold again as the new 2-Year.

**Not scheduled: to decide.** The prices are a page of TreasuryDirect with a
CSV button, not a documented service. The site's
[terms](https://www.treasurydirect.gov/legal-information/terms) allow its
material to be downloaded for personal, non-commercial use, and say nothing of
programs. Its `robots.txt` closes the whole site to crawlers other than its own
search engine's. The auctions come from its
[API](https://www.treasurydirect.gov/legal-information/developers/web-api-terms),
which is made for programs. So both run by hand, two seconds between requests.
Reading one page every evening means giving `treasury-prices` a `schedule`,
once someone has decided that this use is fine.

```bash
# A trial, without the database: Parquet files.
python scripts/fetch_treasuries.py --out data/treasuries 2026-12-18 2026-12-23

ingest run treasury-auctions                                       # under a minute
ingest run treasury-prices --since 2026-12-01 --until 2026-12-23   # about 4.5 s a day
```

A backfill that stops is started again with `--since` and the last day in its
log. The log also warns of each weekday without a file: check that they are
holidays.

### `options-chain-iv`

The implied vols, forwards and discounts of the stored chains, computed at
ingestion from `options.chain_snapshot` (quant-modeling WP 31). The raw chain
stays as yfinance returned it; a method change is a recomputation.

**When it runs.** It reads stored tables and fetches nothing. Its Airflow
DAG has no cron. It runs once the four DAGs it reads from have succeeded
since its last run:
- `options-chain-snapshot`;
- `sp500-prices` (the American spots);
- `dividend-yields`;
- `equity-dividends`, with `equity-splits` (the same DAG).

FRED is read without being waited for, and only what was public at the
session's close (version 9, #131): SOFR for a day is published the next
business day, about 8:00 New York, and the Treasury's yields of a day after
its close, so a session reads the values dated **strictly before it**
(before Friday on Columbus Day, a session without a SOFR release; Veterans Day
likewise). Until version 8 a day recomputed later read its own date's rates.
`curve_date` says which date was read. Not waiting has a cost: `fred-macro` runs
at 23:00 UTC, so an evening run started before it reads one business day further
back than a later recompute, never ahead.

**Which days it computes.**
- A routine run looks back five days, catching up from the last computed
  day after a gap. It recomputes the days whose snapshot changed since they
  were computed (`chain_snapshot_loads.loaded_at`), that were computed by
  another method version, or that were discounted with FRED and whose
  session's index chains have reached `options.chain_history` since.
- `ingest run options-chain-iv --full` recomputes every stored day, whatever
  its state. It is the deliberate command after a method change, from the
  CLI or the DAG's `full` switch (a full run gets 12 hours; it takes about
  1.5 hours over the snapshot history).

**How each day is computed.**
1. **Free parity fit per European (root, expiry):**
   - the chains are `^SPX` (roots `SPX` and `SPXO`, AM-settled, and `SPXW`) and `^XSP`;
   - the fit is a robust regression of `C − P = DF F − DF K` over the
     strikes within 10 % of the money that are two-sided on both sides,
     weighted by 1 / (spread_C² + spread_P²), with Huber's loss.
2. **The day's discount curve**, from the free fits whose slope is reliable:
   at least 14 days, a rate standard error under 25 bp, a dispersion under
   half the parity band, and within 50 bp of their neighbours. Nodes less
   than half a day apart (SPX's 09:30 and SPXW's or XSP's 16:00 settlement of
   one date) are merged by inverse variance: apart, an American expiry of the
   date read the noisier one, 21 bp off on SPY 2027-12-17 (#86). A node's
   maturity runs **from the premium's payment to the exercise's**, not from
   the trade to the expiry (version 8, #111; decided on 2026-12-23): each is
   paid in cash a business day later, so a Friday expiry bought on a Monday to
   Thursday discounts two days more than its calendar maturity, a Monday's
   bought on a Friday two less. A business day is a session of the NYSE other
   than Columbus Day and Veterans Day, when the exchange trades and the banks
   are closed. Sources, assumptions and measurements:
   [`short-end-curve.md`](short-end-curve.md). The zero rate is interpolated
   linearly in that maturity. With fewer than three such nodes,
   the curve is built by the same fits and rules from the index chains of the
   **same session** in `options.chain_history` (ThetaData's end-of-day
   report; source `parity_history`, see below). Without them either, it falls
   back to FRED (SOFR, then the Treasury CMT yields `DGS1MO` to `DGS30`), and
   every quote of the day is flagged `rate_fallback`.
3. **European expiries refitted at the curve's DF**, read at the same years
   from payment to payment (`discount_ttm`), F alone from their own parity.
   The vols keep `ttm`. On a short expiry the free slope's error on DF is tens of points
   of rate; the free DF stays in `free_discount`.
4. **American expiries:**
   - DF from the same curve (WP 31, D3), over the years from the premium's
     payment to the strike's (`discount_ttm`, version 8, #111): a premium is
     paid the next business day, a strike with the shares it buys, T+3 until
     5 September 2017, T+2 until 28 May 2024, T+1 since
     ([`short-end-curve.md`](short-end-curve.md));
   - F from carry, `(S − PV(D)) e^{(r − q)T}`, with S the stored close of
     the session, which earns the rate from the payment of shares bought that
     day to the same delivery (`carry_ttm`). The vols keep `ttm`;
   - the dividends are discrete, projected from `prices.dividends`, **for
     every ticker with a history, the index ETFs included** (see "How
     dividends are projected" below). The trailing yield of
     `prices.dividend_yields` is only the fallback;
   - a dividend is paid at the open (09:30 New York) of its ex-date, so it
     is within an expiry exactly when its ex-date is on or before the
     expiry date.
5. **Per quote:**
   - the OTM side of every strike, and both sides within |ln K/F| < 0.02,
     the ITM one flagged `not_otm`;
   - the bid/ask mid as the price;
   - an American mid is de-Americanized on a 201-step Leisen-Reimer tree.
     `early_exercise_premium` is American − European on the same tree, at
     the σ where Black on `mid − premium` gives σ back (a fixed point);
   - Black-76 is inverted by Jäckel's Let's Be Rational.

**How dividends are projected** (#87). From the dividends whose ex-date is
on or before the session, in the session's shares (`prices.splits`): a later
ex-date is not read, even when recomputing an old day.
- An extra payment (closer to its neighbour than half the usual gap, and
  the further of the two from the usual amount) is left out.
- A **regular payer** (1, 2, 4 or 12 payments a year, two whole years of
  them at even gaps) repeats its last year 52 weeks later, each amount times
  the growth of the last year's total over the previous year's, compounded.
  This keeps SPY's December seasonal.
- Otherwise the **last amount is repeated flat**, at the median gap of the
  last five ex-dates: under two years of history, a missing payment, or a
  change of level (the year's total, or the last payment against its
  year-ago one less that growth, by more than a factor 1.5: a cut, NVDA's
  0.01 to 0.25).
- No ex-date for two gaps: the ticker stopped paying, nothing is projected.

Repeating the last amount flat for everyone, the rule before version 6, left
growth out. OptionMetrics does not: it projects the last dividend at a
constant yield (IvyDB US reference manual 5.0, "Dividends"). Measured by
projecting from every quarter end of 2010 to 2025, against the dividends then
paid, in bp of the spot (bias / mean absolute error):

| Horizon | 452 tickers, flat | projected | SPY, flat | projected |
|---|---|---|---|---|
| 1 year | −6 / 56 | +2 / 51 | −11 / 18 | −1 / 11 |
| 2 years | −32 / 137 | +2 / 125 | −38 / 46 | −2 / 32 |

The projection stays a forecast: at two years its tails are no shorter
(95th percentile 373 bp against 355 over the 452 tickers).

Against the index, ln(F/S) of SPY less ^SPX's plus SPY's fee × T, less each
day's level on 1 to 6 weeks, mean over the 13 parity days of 2026-11-27 to
2026-12-18 (bp):

| SPY expiry | Mar27 | Jun 17 27 | Sep27 | Dec27 | Jan28 | Jun28 | Dec28 |
|---|---|---|---|---|---|---|---|
| flat | −2 | 27 | 5 | 10 | 18 | 18 | 25 |
| projected | −2 | −1 | 2 | 3 | 11 | 8 | 8 |

From December 2027 to December 2028 it grows by 4 bp instead of 15. January
stays above December: SPY pays nothing between them while the index does.

Over the 13 parity days the median call/put IV gap near the forward is
smaller on 8 for SPY and 11 for QQQ.

**The curve of a day without its own index parity** (#93). Treasury yields
are not the option market's financing rate. Over the 64 days stored from
2026-09-12 to 2026-12-18, the rate the session's index options imply in
ThetaData's chains is above FRED's by 38 to 64 bp at one year, 35 to 58 bp at
eighteen months and 23 to 55 bp at two years. Discounted with FRED, the carry
forwards are too low; dividends projected too small hid part of it. SPY's
chain of 2026-11-25, the three checks of
`tests/integration/test_options_chain_iv_spy.py` (skipped in CI):

| Curve | Dividends | Median call/put IV gap (vol points) | Largest gap | Largest carry error (bp a year) |
|---|---|---|---|---|
| FRED | flat | 0.42 | 1.12 | 34.9 |
| FRED | projected | 0.57 | 1.35 | 40.04 |
| `parity_history` | flat | 0.29 | 0.63 | 65.0 |
| `parity_history` | projected | **0.17** | **0.51** | **35.1** |
| limit | | 0.5 | 1.2 | 40 |

- **Same session, another vendor.** Nothing is carried from another day. The
  quotes are of ThetaData's 17:15 New York report, not of the snapshot's
  minute, but a discount factor is a slope in the strike: the level of the
  index does not enter it.
- **Agreement where both exist** (the 13 parity days): the two curves
  are within 10 bp on 37 of the 39 readings at 1, 1.5 and 2 years, 22 bp at
  most. At five weeks both are noisy, up to 98 bp
  apart: 10 bp of the discount factor.
- **When it arrives.** The next morning (06:30 New York). A day computed the
  evening before on FRED is computed again by the next routine run.
- **The flag.** `rate_fallback` means FRED. A day on `parity_history` is
  discounted with its session's own index parity and is not flagged;
  `curve_source` and `discount_source` tell the two apart.

**Why the ETFs take discrete dividends.** WP 31 §4.3 gave them a continuous
yield. On SPY 2026-11-25/26, two inputs went wrong with it:
- yfinance's trailing yield (0.79 %) is below what the stored payments give
  (7.58 $ over twelve months, 1.06 %);
- a continuous yield spreads the December ex-date (1.9 $) over the year.

With the SPX curve, the median call/put IV gap within |ln K/F| < 0.02 went
from 0.82 to 0.27 vol points, and under 0.1 point on every expiry to
February 2027.

**Times.** `ttm` is in years, ACT/365F:
- from the close of the last NYSE session on or before `date` (13:00 New
  York on an early-close day);
- to the settlement: 09:30 New York on the expiry date for the `SPX` and
  `SPXO` roots, 16:00 for every other.

**When the chain is captured.** At 16:20 New York, whatever the daylight
saving (`Source.schedule_timezone`): after the 16:15 CBOE close of the index
options, as near the 16:00 stock close as it can be. Later in the evening
Yahoo serves SPX and XSP with bid = ask = 0 on about 95 % of the chain: the
17:30 captures of 2026-11-30 to 2026-12-02 kept 6 % of SPX two-sided, so
not one expiry had the five pairs a parity fit needs, and the whole
day fell back to FRED (#36). The equity chains stay quoted. SPX and XSP
also trade overnight (Cboe GTH, from 20:15 New York); a snapshot taken
then would not be synchronous with the stored closes.

**An unusable ticker is not registered.** A ticker whose raw chain is not
empty but keeps no quote has no row in `chain_iv_loads` that day, and loses
the rows an earlier computation stored. A registered load is authoritative
for a consumer, and an empty one would hide what it can fall back on
(quant-modeling took SPY's surface from an empty ^SPX load, #36). Its
expiries stay with their rejection reasons. The run logs it as an error, and
fails when that happens on the latest stored snapshot day, after writing
every day. An older day stays unregistered and is recomputed by each routine
run while it is in the lookback, without failing it.

**Rejections and flags.** Quotes are never dropped silently. An expiry
is rejected (`status`, `rejection_reason` in `chain_iv_expiries`; its quotes
flagged `expiry_rejected`) when:

| Exercise | Reason |
|---|---|
| any | `too_few_pairs`: under 5 two-sided pairs (European) or 3 near the money (American) |
| European | `parity_dispersion`: residual dispersion above the median half-band |
| European | `parity_bounds`: over half the pairs outside the bid/ask parity bounds |
| European | `wide_parity_band`: the median bid/ask half-band is above 2 % of the forward, so the quotes do not say where the forward is (#85); no node of the discount curve either. In December 2026 that is ^SPX 2030-12 and 2031-12 (3.8 to 7.6 %); every other index expiry was at 1.1 % or less. American expiries are not concerned: their forward comes from carry |
| European | `unknown_root`: a root whose settlement is not known; no quote rows (`SPXO` until version 9, #130: Cboe publishes its terms, AM-settled as `SPX`) |
| European | `spot_mismatch`: the median of ln(F·DF/S) over the accepted expiries up to 30 days is more than 50 bp from zero, so the chain is not of the stored close's moment; every expiry of the ticker, no quote rows, the ticker unusable that day (#54). The history keeps such a session and flags it instead (bit 1024, #113) |
| European | `non_session_day`: the snapshot is dated a day that is not an NYSE session (a holiday), when Yahoo's index option quotes are a later state of the market; not computed, not registered, a warning rather than an error, and the day's curve comes from its session's chains in `options.chain_history`, or from FRED (#54) |
| American | `parity_dispersion`: the de-Americanized parity forwards near the money spread wider than their half-band |
| American | `no_spot`: no close for the session; no quote rows |

`flags` is a bit set:

| Bit | Flag | Meaning |
|---|---|---|
| 1 | `no_bid` | bid missing or zero |
| 2 | `wide_spread` | (ask − bid) / mid above 50 % |
| 4 | `below_two_ticks` | mid under two ticks (SPX: 0.05/0.10; XSP, SPY, QQQ, IWM: 0.01; other equities: 0.01/0.05) |
| 8 | `stale` | same bid and ask as the previous snapshot, no trade since its session closed |
| 16 | `parity_outlier` | its strike's pair breaks parity: the bid/ask bounds (American: `S e^{−qT} − PV(D) − K ≤ C − P ≤ S − K DF`, S the spot the expiry's quotes imply, see "American parity bounds") or, European, a residual far from the fitted line in units of the pair's half-spread (see "Parity outliers") |
| 32 | `expiry_rejected` | see above |
| 64 | `iv_failed` | no implied vol: no mid, or a price outside Black's range |
| 128 | `not_otm` | the ITM side, kept near the forward for the call/put diagnostic only |
| 256 | `short_maturity` | under 7 days |
| 512 | `rate_fallback` | DF from FRED, not from the session's European parity |
| 1024 | `spot_mismatch` | history only: the chain is of another moment than the stored close (#113, see `options-chain-history-iv`) |
| 2048 | `off_grid_strike` | no listed contract can have this strike: the row is corrupt (see "Impossible strikes"). Always with 64: no implied vol is computed |

A bit never changes meaning; new ones are added. The thresholds are starting
values, to be fixed by WP 31's literature review (lot L0).

**Which quotes to use.** `flags = 0` is not "a usable quote": bits 512 and
1024 describe the session, not the quote, and are set on every quote of some
sessions whose expiries are accepted (`rate_fallback` on ^SPX's 2010-05-06 and
2020-03-16, `spot_mismatch` on 2011-08-04 and 2025-04-02). A filter on
`flags = 0` drops them whole, and they are mostly violent sessions. The
recommended filter excludes the bits that say something of the quote:

```sql
-- no_bid 1, wide_spread 2, below_two_ticks 4, parity_outlier 16,
-- expiry_rejected 32, iv_failed 64, not_otm 128
WHERE flags & 247 = 0
-- add 256 (short_maturity) to leave out expiries under 7 days: & 503
```

`stale` (8) is never set in the history; in the snapshot it is for the
consumer to weigh. With `rate_fallback`, DF is FRED's; with `spot_mismatch`,
the stored close is not the chain's underlying (below). `off_grid_strike` needs
no bit of its own in the filter: its quotes carry `iv_failed`.

**Impossible strikes (#124).** On 2024-07-09, 4,088 ^SPX rows of the history
have strikes such as 180.80 or 1,265,091.25, and 20 rows of 2023-08-16 have
strikes that are not multiples of 5. Computed like the others, 2,717 of the
first passed the filter above. The rule (`data_ingest/options/strikes.py`):

| Options | A strike is a multiple of |
|---|---|
| roots `SPX`, `SPXW`, `SPXO`, `SPX/SPXW` | 5 |
| root `XSP` | 0.50 |
| every option, ETFs and stocks included | 0.001, and under 100,000: what an OSI symbol can write |

A row that breaks it stays in the raw chain, as the source gave it: the loaders
of `options.chain_history` log it and `scripts/check_chain_history.py` counts
it. In `chain_iv` and `chain_history_iv` its quote is flagged 2048 and 64, with
no European price and no vol, and no parity fit reads it, so the other numbers
of the session are those of the chain without it. An index expiry left with
under 5 pairs is rejected (`too_few_pairs`) and, as always then, has no quote
rows at all.

- **ETFs and stocks have no tighter rule**: a split or a special dividend moves
  the strikes of real contracts off the listing grid.
  `scripts/check_strike_grid.py` counts theirs that are not multiples of 0.50.
- **What the scan of 28 December 2026 found** (`scripts/check_strike_grid.py
  --files`, the four tables, every ticker): two sessions, both in the history,
  none in the snapshot. The vendors' files hold exactly as many of these rows as
  the tables, so the load is not at fault.
  - 2024-07-09, ThetaData: 4,927 of ^SPX's 27,776 raw rows and 4,497 of ^XSP's
    17,523. The file is corrupt.
  - 2023-08-16: 38 raw rows of ^SPX, in ThetaData's file and in OptionsDX's, from
    1,206 to 5,628 in both. The same count and range at two vendors point to what they
    share, the exchange's feed or a listing made by mistake, not to a corrupt file.
    Which one is not known; they are flagged all the same.
  - QQQ has strikes that are not multiples of 0.50 in 2014-2016 and from 2023, with
    the same counts from ThetaData and the GitHub mirror in 2023 and 2024
    (18,414 and 527,326 rows): real contracts, which a tighter rule would lose.
- **A corrupt strike that falls on the grid is not seen.** A session with many
  strikes off it is to be reloaded, not only filtered.
- **Sessions computed before the rule keep their rows** until they are
  computed again. `scripts/check_strike_grid.py` (read only) lists them for
  every ticker of the four option tables, with the rows that still pass the
  filter; `--files` says whether the vendor's file has them too.

**Parity outliers (#114, version 7).** A European pair is one when its
residual from the fitted line, |C − P − DF (F − K)|, exceeds

- its half-spread, half the sum of the two legs' spreads: the bid/ask parity
  bounds; or
- both half of its half-spread and four times the expiry's usual residual
  (1.4826 × the median), all in units of each pair's own half-spread.

Near the money, where the two legs' spreads are alike, half of the pair's
half-spread is a mid wrong by one half-spread of its leg. Until version 6 the
residual was in points and measured from the median residual: some evenings
the wide in-the-money wings are the majority, all off the line on one side,
and the strikes near the money were the ones flagged. The line itself is
unchanged: forwards, discounts, vols and rejections are those of version 6.

Measured on every pair of the accepted ^SPX expiries of the history (2010 to
2026, 11.4 M pairs within 10 % of the money). "Bad" is a judge independent of
the parity: the OTM mid is more than its own half-spread off the smile of its
neighbours.

| | Version 6 | bounds only | 4σ in half-spreads, no floor | Version 7 |
|---|---|---|---|---|
| pairs flagged, \|ln K/F\| < 2 % | 5.1 % | 1.7 % | 5.3 % | 2.8 % |
| pairs flagged, 5 to 10 % | 6.5 % | 0.6 % | 2.3 % | 1.0 % |
| bad quotes flagged, < 2 % | 27 % | 25 % | 30 % | 29 % |
| flagged quotes that are bad, < 2 % | 9 % | 26 % | 10 % | 18 % |
| bad quotes flagged, 2 to 10 % | 13 % | 9 % | 11 % | 10 % |
| expiry-days of 7 to 100 days with over half of the < 2 % strikes flagged | 1,271 | 224 | 637 | 285 |

The bit is a check of the *pair*. In the wings the in-the-money leg is wide
and hides an error of the OTM one: it finds few bad OTM quotes there, before
and after, and is no substitute for a check of the smile.
What is left near the money is mostly OptionsDX in 2019-2023, whose call and
put mids disagree there; on 0.24 % of the expiry-days the whole neighbourhood
of the money is off the line by more than half a half-spread, a few basis
points of forward.

**American parity bounds (#117, version 10).** S in the bounds is the spot
whose forward is the expiry's `parity_forward`, not the stored close. The
options and the close are quoted at different moments, and the gap (a median of
7 to 19 bp of the spot on SPY, QQQ and IWM) is wider than the half-band on
45 to 68 % of the accepted expiries: until version 9 the bit then fell on pairs
whose call and put agree with each other. It now says that a pair disagrees
with the other pairs of its expiry.

- `carry_forward_gap` still holds the gap from the close. It is a property of
  the expiry, and the bit no longer reports it.
- The forward and the vols are unchanged: they rest on the close. Near the
  money a gap of g (a fraction of the spot) moves a call's vol by about
  g √(2π / T) / 2 and the put's by as much the other way: 0.44 vol point for
  10 bp at 30 days. A consumer that needs better filters on
  `carry_forward_gap`, or averages the two sides near the money.
- An expiry with under 3 pairs near the money, rejected anyway, keeps the
  bounds at the close.

Measured on the stored history on 2026-12-28 (`scripts/diagnose_parity.py
--section bounds`, one session in 63, quotes within 2 % of the forward of the
accepted expiries):

| Source | IWM, before → after | QQQ | SPY |
|---|---|---|---|
| ThetaData | 16.8 → 0.2 % | 17.6 → 0.6 % | 14.6 → 0.2 % |
| GitHub mirror | 26.8 → 0.3 % | 29.4 → 0.8 % | 24.2 → 0.6 % |
| OptionsDX | | 14.1 → 2.1 % | 13.0 → 2.8 % |

The bit is still no check of the smile. Before, it was set on 20 to 37 % of the
quotes off their neighbours' smile by more than their half-spread, but on 13 to
29 % of all quotes: little better than chance. Now it finds 0.4 to 3.9 % of them.

**What the OptionsDX rejections of 2019-2021 are (#83, #120).** Same script,
2026-12-28. The vendor's quotes are noisier than their own spreads; the checks
are right and are unchanged.

- *SPY and QQQ (#83).* 53 and 23 sessions violate parity. On them the median
  dispersion is 3.4 and 4.0 bp of the forward, against 0.2 and 0.3 bp in the
  GitHub mirror on the same contracts, with half-bands alike. The calls and the
  puts are both 3 to 5 half-spreads from the mirror's. No leg is left from the
  session before, and few expiries span an ex-date. Ordinary OptionsDX sessions
  are noisier than the mirror too (1.3 bp): these are the tail. Many are
  violent sessions or month ends, which suggests legs quoted at different
  moments; nothing stored proves it, since the file has one time per session.
- *Two of them are not a defect*: SPY on 2018-09-19 and 2019-09-19, when every
  expiry spans the ex-date and the mirror is as dispersed.
- *^SPX (#120).* 390 expiries of 14 days to one year are rejected on
  `parity_dispersion` from June 2020 to January 2021. Their forwards are as good
  as the accepted ones' (1.4 bp from the line between their neighbours, 4.1 at
  the 90th percentile, both the same). Their quotes are not: 40 % of the OTM
  quotes are off their neighbours' smile by more than their half-spread, against
  16 % on the accepted expiries of the same sessions and none (median) on the
  other sessions. A dispersion counted in each pair's own half-spread would take
  back 187 of the 390, whose quotes are off the smile 35 % of the time.
- *For a consumer.* The `forward` of an expiry rejected on `parity_dispersion`
  can be used; its quotes only with a tolerance above their spread. Do not drop
  the sessions below from a backtest: they are often the violent ones. For
  SPY and QQQ, take the mirror's chain on those days; it has none to compare
  for SPY's two sessions of 2010 and five of June 2016.

The sessions of #83, by month and day:

- SPY 2010: 03-03, 03-18.
- SPY 2016: 06-02, 06-03, 06-06, 06-07, 06-08.
- SPY 2018: 04-27, 06-27, 09-19.
- SPY 2019: 06-27, 07-19, 08-07, 08-23, 09-19, 10-07, 10-17, 10-28, 10-30, 12-05, 12-30.
- SPY 2020: 02-27, 03-06, 03-25, 03-31, 04-30, 05-29, 06-29, 08-24, 08-31, 09-14, 10-02,
  10-29, 11-02, 11-09, 11-30, 12-03, 12-09, 12-23, 12-30.
- SPY 2021: 01-15, 01-21, 01-27, 01-28, 01-29, 02-01, 02-08, 02-10, 02-18, 03-01, 03-03,
  03-05.
- SPY 2023: 08-15.
- QQQ 2012: 08-31.
- QQQ 2016: 09-07.
- QQQ 2017: 03-06.
- QQQ 2019: 06-03, 08-05, 08-23, 10-07, 11-07.
- QQQ 2020: 08-24, 09-09, 10-14, 10-29, 10-30, 11-03, 11-10, 11-16, 11-30.
- QQQ 2021: 01-29, 02-19, 03-04.
- QQQ 2023: 01-04, 07-31, 12-29.

**Tables.**
- `options.chain_iv`: one row per kept quote and day, keyed like the chain:
  `(date, ticker, expiry, root, option_type, strike)`. The columns are those
  of WP 31 §4.2.
- `options.chain_iv_expiries`: one row per (date, ticker, expiry, root), with
  the following columns:
  - F and DF, and their sources;
  - `implied_rate` (−ln DF / T) and `implied_yield` (r − ln(F/S) / T, S the
    stored close, so contaminated by any asynchrony). Under two months
    `implied_rate` is mostly noise: [`short-end-curve.md`](short-end-curve.md);
  - `discount_ttm` (version 8, #111): the years DF discounts over, from the
    premium's payment to the exercise's, for every ticker. So `implied_rate`
    is not a zero rate on a short expiry (one day to a Friday carries three
    days of interest): −ln DF / `discount_ttm` is, where it is above 0. It is
    0, and DF 1, when both payments fall on one day (Friday 11 to Monday
    14 October 2024, Columbus Day): test it before dividing. NULL on the rows
    of an earlier version;
  - `carry_ttm` (version 8, #111): for an ETF or a stock, the years the spot
    is carried over to the forward, between two payments of shares. It is
    `discount_ttm` since 28 May 2024, one business day less since 5 September
    2017, two before. NULL for ^SPX and ^XSP, whose forward is read from
    parity;
  - the free parity DF and its standard error (European);
  - the parity forward near the money and its gap from the carry forward
    (American);
  - the dispersion and half-band;
  - the pair and bound-violation counts;
  - the status and reason.
- `options.chain_iv_loads`: the load registry, one row per (ticker, date),
  written in the same transaction as the quotes. It holds:
  - `row_count` and `checksum`, the md5 of the rows as text, ordered like
    the chain's, with the settings of `chain_snapshot_loads`;
  - `method_version`: that of the last change to the ticker's kind of chain,
    European or American (an ETF's rows stayed at 6 while version 7 changed
    only the European chains; versions 8 and 9 change the curve, so both;
    version 10 changes only the American chains, and numbers both);
  - `valuation_time`;
  - the curve's source and date;
  - the spot and dividend dates;
  - `dividend_source` (`discrete`, `yield` or `none`; NULL for SPX and XSP)
    and `dividend_count`, its rows in `chain_iv_dividends`.
- `options.chain_iv_dividends`: the cash dividends the American forwards
  were built from (#41), one row per (date, ticker, ex_date), for the
  registered tickers whose dividends are `discrete`, up to their last
  accepted expiry:
  - `amount`, per share;
  - `projected`: projected from the history, or stored in `prices.dividends`
    (announced);
  - `ttm`: from the valuation time to 09:30 New York on the ex-date;
  - `method_version`.

  An expiry's forward is reproduced from it to rounding:
  `F(T) = (S − Σ_{ttm_i ≤ T} amount_i e^{−r ttm_i}) / DF(T)^c`, with S, r
  (`implied_rate`), DF and `c = carry_ttm / discount_ttm` from
  `chain_iv_expiries`: 1 since 28 May 2024, and on the rows of an earlier
  version (F is the numerator when `discount_ttm` is 0). SPX, XSP and the
  tickers on a yield have no rows.
- A ticker whose recomputation keeps no quote loses its earlier rows and its
  registry row, so the four tables always describe one computation.

**Measured on 2026-11-25/26:**
- SPX's one-year ATM vol is 19.6 %; SPY's, de-Americanized, 20.0–20.2 %.
- The SPX implied rate runs from 4.4 % to 5.1 %.
- A full day of the ten American tickers takes about a minute; the three
  of 2026-11-26 (SPX, XSP, SPY), 20 s.

`dividend-yields` tracks the same universe less the index options (imported
from `options_chain.py`, not a second list; `^SPX` and `^XSP` take their
forward from their own parity) because it exists to serve the same
consumer: Dupire needs a dividend yield to build a forward, and
`sp500-prices` doesn't carry one. A ticker Yahoo gives no yield for, or an
implausible one (above 20 %), has no row that day rather than a zero: a
consumer reads the ticker's latest stored yield.

It also covers the equities of the CAC 40, DAX, FTSE 100 and Nikkei 225 (the
universe of `intl-equity-prices`), for quant-modeling's products on them
(#30). Their yield is computed, not read from Yahoo's `.info`, whose
trailing yield divides a dividend in the paying currency by a price in the
quote's: a London line in pence came out a hundred times too small. It is
the dividends detached in the 365 days up to the last close, over that
close, from one daily download of the year (dividends and close in the same
unit). A line with under a year of history has no row; a full year without
a dividend is a yield of zero.

`ecb-fx` stores the ECB's euro reference rates for every currency it
publishes, daily since 1999: `value` is the number of units of `currency` per
euro, and any cross rate follows by division (USD/JPY = JPY per EUR ÷ USD per
EUR). It complements `fx-rates` (FRED H.10, USD pairs at noon New York).

`intl-equity-prices` extends `sp500-prices` to the CAC 40, DAX, FTSE 100 and
Nikkei 225 — every constituent and the index itself, daily OHLCV from yfinance
since 2000. Prices are stored in the line's ISO currency, per row: London
quotes in pence (GBp) are divided by 100, and the few FTSE lines quoted in USD
or EUR stay so. Yahoo publishes no option chains outside the US, so these
markets have prices only. `equity-universe` says which ticker is in which
market (S&P 500 included), with names and currency; a company that leaves an
index keeps its row with an older `as_of`, so the current composition is each
market's latest `as_of`. The lists are committed files
(`sources/data/constituents/`), regenerated by
`scripts/refresh_index_constituents.py` from Wikipedia when an index
rebalances — a reviewed diff rather than a scrape at every run.

`intl-rates` is the non-USD counterpart of `fred-macro`'s rates: EUR, GBP,
CHF and JPY reference rates and government curves, straight from the central
banks and treasuries that publish them for free, with no API key — the ECB
(€STR and its compounded averages, the deposit rate, monthly Euribor averages,
the euro-area AAA zero-coupon curve 3M → 30Y), the Bank of England (SONIA,
Bank Rate, nominal gilt par yields 5/10/20Y), the SNB (SARON and its compound
rates), the Bank of Japan (TONA) and Japan's Ministry of Finance (JGB par
yields 1Y → 40Y). One long table, `(series_id, date, value)` in percent — the
shape of `macro.fred_series` — with ids like `EUR.ESTR` or `JPY.JGB_10Y`; the
catalogue, with each series' kind and tenor, is `CATALOG` in the source file.
What is *not* free is not there: OIS swap curves in every currency, and daily
Euribor fixings (an EMMI licence). The SNB stopped publishing Confederation
bond yields in 2025, so CHF has no government curve. Each provider is fetched
independently; one being down costs only its own series.

`sec-fundamentals` and `sec-filings` read SEC EDGAR for the S&P 500 (no key,
but `SEC_USER_AGENT` must name you with a contact address, or EDGAR answers
403). `sec-fundamentals` covers every member since XBRL began in mid-2009, those
that have left included ([below](#past-members-in-sec-fundamentals)); `sec-filings`
covers today's. The first stores ~80 chosen XBRL concepts from every 10-K and 10-Q —
income statement, balance sheet, debt, cash flows — under their raw XBRL
names, one row per fact *and filing*: a 10-K restates prior years, and keeping
each filing's figure with its `filed` date keeps the table point-in-time.
Which tag means "revenue" for a given company is left to the consumer. The
second lists the filings themselves, with the URL of each document, the
company name and its SIC industry.

`fundamentals-items` makes the choice of tag once, for the signals that need
named accounting items: book equity as Fama and French define it (with its
components), total assets, revenue, cost of goods sold, gross profit
(Novy-Marx), net income, common dividends, debt and the common shares
outstanding (for market equity). One row per (company,
item, period, filing), computed inside each filing from its own facts, so
the table stays point-in-time: read the latest row with `filed <= d`. Each
item tries its tags in a documented order of preference and has **no row**
when none is tagged, never a zero; `concept` says which tag or formula gave
the value. `fundamentals-item-coverage` measures, per year, the share of the
S&P 500 members of the time that have each item, as a backtest could have
read it. The mapping, the measured coverage and what can be wrong are in
[fundamentals-items.md](fundamentals-items.md).

Six companies tagged the lines of their cost apart (#156), in tags
`sec-fundamentals` now stores for them, and `CostsAndExpenses` is stored for every
company (#160). **Once after deploying this change**,
fetch the history, then compute the items again:
`ingest run sec-fundamentals --full`, then
`ingest run fundamentals-items --full` and
`ingest run fundamentals-item-coverage`. The first cannot be limited with
`SEC_TICKERS`: two of the six, DISH and the former International Game
Technology, left the index and no longer have their symbol. In the other order, most of these
costs disappear: the tags are not there yet.

`sec-split-costs` reads what the company facts API leaves out: the cost of
revenue of the 10-Ks that give it only by product, service or line of business
(GE, RTX, Verizon...). It opens the XBRL files of each 10-K without a total
cost, and writes the sum of the parts only when the filing's own income
statement proves it, with the reason when it does not
([details](fundamentals-items.md#costs-split-by-product-92)).
`fundamentals-items` then has a `cost_of_goods_sold` and a gross profit for
that year. A routine run reads the 10-Ks of the last 30 days and those never
read, one or two requests per 10-K without a total cost. The first run reads
them all, some 4,100 on 2026-12-28: start it by hand, a scheduled run has 30
minutes. A 10-K EDGAR does not serve is skipped, logged and read by the next
run. **To resume a run that stopped, run it again without `--full`**; `--full`
reads everything again, after a change of the rules.

#### Past members in `sec-fundamentals`

`sec-fundamentals --full` asks EDGAR for the company of every stay of
`sp500-membership` that reaches 2009-06-15 (`sp500-ciks`); before #60 it asked
for today's members only, so that a backtest of 2012 saw the survivors. A
routine run asks for today's members and for those that left in the last two
years, and logs how many past members have no facts yet: **run `--full` once
after deploying this change**, then `fundamentals-items` and
`fundamentals-item-coverage` follow. Measured on 2026-12-27 on a test
database: 330 past companies, of which 8 have no XBRL facts at EDGAR (gone in
2009-2010), 1.4 million of the 4.4 million facts of `sec_facts`, whose size
goes to 1.4 GB, and `items` to 0.4 GB, indexes included.

**Join on `cik`, not on `tickers`**, for a past date: `prices.sp500_ciks` gives
the CIK of each stay (query in its docstring). A symbol two companies had is on
the latest one only; nine past companies have an empty `tickers` for that
reason (Dow Chemical, the first Dell...).

`dtcc-swaptions` and `dtcc-swap-rates` read the interest-rate file that
DTCC's swap data repository publishes every day under the CFTC's public
dissemination rule: every swap and option traded by a US person, with its
rates, dates, notional and premium, and no counterparty. It is the only free
source of *traded* interest-rate option prices — there is no free swaption
volatility surface, but there are the trades one is built from. The first
source stores the European swaptions of every currency as published (about
1,500 messages a day, half of them on USD SOFR swaps); premium over notional,
inverted through Bachelier's formula, is an implied volatility. The second
stores par swap curves, 1Y to 30Y — SOFR, and for the euro €STR and Euribor,
the swap EUR swaptions are written on: the median fixed rate of the day's
spot-starting swaps per tenor, with its quartiles and the number of trades —
the curve a swaption's forward rate has to be read on, and the swap curve
FRED does not have. The rows are raw; the rules a consumer needs (new trades
only, capped notionals, platform straddles that carry the premium of both
legs) are in the swaption source's docstring. **The files stay downloadable
about two years**, then move to cold storage: `--full` backfills that much,
and a day not ingested in time is gone. The three swap curves come out of one
file per day; `--product` limits a run to some of them, and `--dry-run` compares
what a run would write with what is stored, writing nothing: see
[operations.md](operations.md#backfilling-the-swap-curves).

`dtcc-fx-options` reads the foreign-exchange file of the same repository:
the vanilla options of every currency pair, about 5,000 messages a day, a
quarter of them on EUR/USD, with strike, expiry, the two amounts exchanged at
exercise and the premium. Implied FX volatilities are not published for free;
premium over notional, inverted through Garman-Kohlhagen's formula, is one
(6 to 7 % on EUR/USD in October 2026). Rows are raw, and the rules are in the
source's docstring: new trades only, capped amounts, one trade reported
several times, the side the option type refers to. Most trades expire within
three months and few beyond a year, so a long-dated volatility is an
extrapolation. Barrier, digital and non-deliverable options are left out.
A file is 3 MB and 70,000 rows: **backfill with `--since`, a few months at a
time**, rather than `--full`, which holds two years of rows in memory at once.

`dtcc-cds-trades` reads the credit file of the SEC's side of the same
repository: the single-name credit default swaps, 500 to 3,000 messages a weekday,
with the reference entity, maturity, coupon, upfront payment and sometimes the
spread. Aggregate spreads by rating come from FRED; this is the only free
source here of a spread *by issuer*.

- What it gives on banks that issue structured notes, 11 November to 25
  December 2026, 33 weekdays, cancelled trades and repeated
  reports left out (`scripts/measure_cds_coverage.py`):

  | Senior CDS | New trades | Days with a trade | Days with a published spread |
  |---|---|---|---|
  | Bank of America | 93 | 26 | 13 |
  | Citigroup | 84 | 24 | 12 |
  | Goldman Sachs | 94 | 25 | 10 |
  | JPMorgan Chase | 38 | 15 | 9 |
  | Morgan Stanley | 78 | 21 | 11 |
  | Wells Fargo | 33 | 16 | 6 |
  | Barclays PLC | 11 | 8 | 0 |
  | UBS Group | 19 | 10 | 0 |
  | HSBC Holdings | 19 | 8 | 0 |
  | BNP Paribas | 35 | 14 | 0 |
  | Société Générale | 18 | 8 | 0 |
  | Crédit Agricole | 22 | 11 | 0 |
  | Deutsche Bank | 9 | 8 | 0 |

- **A curve needs the upfronts**, not only the published spreads, and so a
  discount curve and a hazard-rate model: rows are raw, the conversion is not
  done here. The rules it takes are in the source's docstring: an upfront has
  no sign, includes the accrued coupon, and goes with the capped notional on a
  capped row (927 trades that give both: median 0.98 of the upfront a rough
  model gives for the published spread and notional).
- **A trade is not a quote**: most days an issuer trades at one or two
  maturities, mainly five years.
- Files older than the other DTCC ones are still there (2 September 2024 on 26
  December 2026), 100 kB a day. How to load them:
  [operations.md](operations.md#backfilling-the-cds-trades).

`rating-default-rates` stores the historical one-year default rate of each
rating category — for S&P, Moody's and Fitch, per calendar year: how many of
the corporate issuers rated `BB` on 1 January defaulted during the year, and
that count as a percentage. It is what a regulatory capital formula calls a
probability of default, as opposed to the one a credit spread implies (which
also pays for bearing the risk, and is several times larger). The agencies'
own default studies are the usual reference, but their terms forbid storing
or redistributing the tables; the same statistics, in a regulated format, are
reported by each agency to ESMA, which publishes them in its central
repository (CEREP) and allows reproduction with acknowledgement. S&P's
figures there start in 2000 and, averaged, match its own long-run study to a
few basis points. Rows are as published — each agency's own scale, percent —
and a year an agency did not report is absent rather than zero; what a
consumer must know (the cohort is the agency's EU entity, no denominator is
published) is in the source's docstring. `--full` takes about twenty minutes:
the repository answers one query in ten seconds.

`equity-raw-prices`, `equity-dividends` and `equity-splits` are what a
backtest reads ([quant-backtest](https://github.com/HadrienT/quant-backtest)
keeps a book in shares and cash). The first stores daily bars **as quoted on
the day, adjusted for nothing**: Apple closed at 111.94 on 2000-01-03, which
Yahoo serves as 0.9994 after four splits. The other two store the events
apart: the dividend per share as counted on its ex-date, and the split ratio
as new shares per old share. A stored row never changes when a later split
happens. With `P` the close, `D` the dividend and `s` the ratio of the day,
the total return is `s (P_t + D_t) / P_{t-1} - 1`;
`scripts/verify_raw_prices.py` checks the stored rows against a fresh
download. A bar that cannot be a quote (a price at or below zero, a high
under the low, a close outside the day's range) is not stored and the run's
log says so; a day without a quote has no row. The universe is the S&P 500,
23 broad and sector ETFs (SPY, QQQ, IWM, VTI, URTH, EFA, EEM, TLT, IEF, LQD,
HYG, GLD and the eleven SPDR sector funds) and `^SP500TR`. **The total-return benchmark is
SPY with its dividends**; the index is there to compare with. What Yahoo gets
wrong, spin-offs above all, is in `_equity_raw_common.py`.

`sp500-membership` is the history of the index since 1996: one row per stay
of a ticker, with the day it entered and the day it left, so that the
universe of a backtest on a past date is the membership on that date and not
today's. The same file is the universe of every S&P 500 source: today's
members for the SEC sources, and for the price sources those that left in
the last two years as well, so that nobody has a ticker list to keep. The file is committed (`sources/data/sp500_membership.csv`) and
regenerated by `scripts/refresh_sp500_membership.py`. **It does not remove
the survivorship bias**: Yahoo has no prices for a delisted company, so 531
of the 1,214 tickers the file had before #96 have prices, and 186 of the
members of January 2000. The ETFs have none. No free source closes that
gap; the paid ones were compared, and none bought, on 2026-12-27 (#88).

**Two companies, one symbol** (#96). The base file writes an old stay under the
company's last symbol, and one that took the symbol of the member it bought
hid it: Tyco under `JCI`, ACE under `CB`, Chase under `JPM`. The index had 487
members in 1996. Twenty-four stays were added, under the symbol the company had
while the other held the shared one (`TYC`, `ACE`, `WPI` then `ACT`, `CMB`...),
and the shared symbol has one stay per company, cut the day it changed hands:
500 members on the first of every month from 1996 to 2014, when Google's second
share class came in. **Prices do not know that**: Yahoo files under `JPM` the
history of Chase, so before 2001 `prices.raw_daily` has Chase's bars where
the member was J.P. Morgan & Co. Eighteen symbols are in that case, `HANDED_OVER`
in the script, before the day it gives.

The file corrects its base on three stays, reviewed by hand in the script:
Coca-Cola Enterprises was there twice in 2016 (`CCE`, and a false `CCEP`), and
Michael Kors twice from 2016 to 2018 (`KORS`, and `CPRI` before the symbol
existed). A run deletes from `sp500_membership`, `sp500_ciks` and
`sp500_delistings` the stays the file no longer has.

`sp500-ciks` is the SEC number (CIK) of the company of each stay, and how it was
found: the key from a past member to its filings. Every stay has one but those of
First Republic and Signature Bank, which filed with the FDIC. The names of the
companies since 1996 come from [fja05680/sp500](https://github.com/fja05680/sp500)
(MIT), matched to EDGAR's index of annual reports, and 55 are reviewed by hand.
They also showed 18 CIKs to be of another company that has the symbol today
(`AIT` was Ameritech, `MD` McDonnell Douglas), corrected on 2026-12-27.

`sp500-delistings` says, for each stay of the membership that has ended,
whether the company stopped trading and why, from SEC EDGAR: the Form 25 /
25-NSE that removes a class from its exchange (its rule provision is the
reason: merger, exchange decision, issuer withdrawal...), else the Form 15
that ends the registration. Each stay gets a `status`: `delisted`,
`reorganised` (the shares went on as those of a successor registrant, named
by its Form 8-K12B: HollyFrontier into HF Sinclair), `deregistered`, `symbol_change`, `still_trading` (dropped from the index,
the company still has a ticker), `not_found` or `no_cik`. Which company a
past ticker was is the hard part: `sources/data/sp500_ciks.csv`, committed
and regenerated by `scripts/refresh_sp500_ciks.py` after each refresh of the
membership, says it and how it was found. **The delisting return is not
here**: no free source has it (CRSP's `DLRET` is licensed), so a backtest
applies a declared rule, Shumway (1997). What can be wrong is in the
module's docstring.

Computed on 2026-12-27 from EDGAR on the 808 stays that had ended
(`scripts/measure_delisting_coverage.py` measures the stored table):

| ended in   | stays | delisted | reorganised | deregistered | still trading | symbol change | not found |
|------------|------:|---------:|------------:|-------------:|--------------:|--------------:|----------:|
| 1996-2000  |   192 |     0 %  |       0 %   |      56.2 %  |       30.7 %  |         5.2 % |    7.8 %  |
| 2001-2006  |   136 |  37.5 %  |       0 %   |      22.8 %  |       35.3 %  |         3.7 % |    0.7 %  |
| 2007-2014  |   189 |  56.1 %  |       3.2 % |       2.6 %  |       38.1 %  |         0 %   |    0 %    |
| 2015-today |   291 |  40.2 %  |       0.7 % |       0.7 %  |       44.7 %  |        13.4 % |    0.3 %  |
| all        |   808 |  33.9 %  |       1.0 % |      18.1 %  |       38.2 %  |         6.7 % |    2.1 %  |

So 98 % of the exits are explained (a Form 25 or 15, a company still
reporting, a change of symbol), against 70 % before the companies that left
before 2007 were known (#68). The 17 `not_found` have their company but no
filing that says how it ended; 15 of them left before 2001. A `deregistered`
stay has the date of its Form 15 and no reason: before Form 25 came to EDGAR,
nothing there tells a merger from a failure. Of the 274 `delisted`, 221 are
mergers (`substituted`), 11 exchange decisions, 2 issuer withdrawals, 1 a
redemption, 37 give no reason (filed on paper, or by the issuer without a box
to read), and 2 are banks that filed with the FDIC and failed (Signature, First
Republic); 225 were filed within five days of the exit.
Checked on 2026-12-19 against Wikipedia's account of the exits that it describes as the
removed company being acquired: 78 of 82 are `delisted`, the other four
`deregistered` or a change of symbol (Discovery into Warner Bros.
Discovery). The only changes of symbol paired before 2019 are 18 of the stays
that #96 split (`CMB` into `JPM`, `TYC` into `JCI`), each checked by hand. None is
missed: the membership's base file writes the other stays of before 2019 under
the later symbol (Anthem is `ANTM` from 2002), so they have no exit to pair. Wikipedia's history
shows 36 such changes from 2007 to 2018 with no exit within 60 days; the three
that have one are mergers (MeadWestvaco, Kraft, Dow). How each CIK
was found agrees with Wikipedia's CIK column on 595 of 599 stays (EDGAR's
ticker map), 687 of 687 (name) and 245 of 248 (full-text search).

`sp500-sectors` gives the sector of each member as it was classified at the
time, in two schemes: `gics`, the sector the index uses, from 2007-03-06, and
`sic`, the Fama-French 12 and 49 industries of the SIC code in the header of
each 10-K, from 1996. The rows of a stay cover it without a hole; where the
sources say nothing the sector is NULL and `evidence` is `unknown`, never
today's sector carried back. The three revisions of the GICS structure have
the day the index applied them (2016-09-19, 2018-09-24, 2023-03-20); any other
change has the day Wikipedia first showed it, which is late by days or weeks,
never early. The `sic` file is committed (`sources/data/sp500_sic_sectors.csv`),
the `gics` one is only on the server ("Terms of use"); both are regenerated by
`scripts/refresh_sp500_sectors.py` after each refresh of the membership and its
CIKs (a test fails when a stay has no row). Where the `gics` file is missing, a
run writes `sic` alone, warns, and leaves the table's `gics` rows as they are. What can be
wrong is in the module's docstring.

Share of the members of the first trading days of the year whose sector is
known (`gics` on 2026-12-20, `sic` on 2026-12-27, printed by the script):

| on 2 January | `gics` | `sic` |
|--------------|-------:|------:|
| 1996         |    0 % |  50 % |
| 2000         |    0 % |  90 % |
| 2004         |    0 % |  94 % |
| 2007         |  0.4 % |  93 % |
| 2008         |   96 % |  94 % |
| 2010         |   99 % |  96 % |
| 2011 on      |  100 % | 96 % to 99 % |

`french-factors` stores the daily Fama-French factors from Kenneth French's
data library: the three-factor set since 1926, the five-factor set since
1963, momentum, and the risk-free rate, **in percent, as published**. The
library revises its history at each CRSP vintage, so the table is versioned
like `fred-macro`; `factors.french_daily_latest` is the current vintage.
`SMB` differs between the two sets: take the factors of one regression from
one `dataset`.

`q-factors` stores the q5 factors of Hou, Xue and Zhang from their data
library at global-q.org (`R_MKT`, `R_ME`, `R_IA`, `R_ROE`, `R_EG` and the
bill rate `R_F`), daily and monthly as published, since January 1967 and
**in percent**. A monthly row is dated on the month's last calendar day. The
library is released once a year with the sample ending in the previous
December, and each release revises the history (the July 2026 one moved to
CRSP's CIZ files), so the table is versioned; `factors.q_factors_latest` is
the current vintage. Its `R_MKT` and `R_F` are not French's `Mkt-RF` and
`RF`: take the factors of one regression from one table.

**AQR's data sets (BAB, QMJ, time-series momentum) are not stored.** AQR's
terms of use (https://www.aqr.com/Terms-of-Use, read on 2026-12-15) say
that "You may not reproduce, modify, copy, alter in any way, distribute
[...] or publish any information obtained from this Website without AQR's
express prior written consent", and the data set pages grant nothing more.
Copying the files into this database is a copy; it needs AQR's written
consent first. Instead (#69), **BAB and TSMOM are rebuilt from their papers'
methods** on the data held here: `bab-factor` (Frazzini and Pedersen 2014, on
the S&P 500 members point in time) writes `factors.bab`, `tsmom-factor`
(Moskowitz, Ooi and Pedersen 2012, on 24 equity indices, commodity series,
currencies and Treasury yields) writes `factors.tsmom`, both monthly and
daily and **in decimal**. They are replications, with a survivorship bias
for BAB and a thin, partly proxied universe for TSMOM; the method and every
departure from the papers are in [replicated-factors.md](replicated-factors.md).
QMJ is not rebuilt; the accounting items of past members it needs are there
since #60.

`index-futures-daily` stores the daily settlement of each quarterly
contract of the E-mini and Micro E-mini S&P 500, Nasdaq-100 and Russell 2000
(ES, MES, NQ, MNQ, RTY, M2K): one row per contract and per CME trade date,
**not a continuous series**, so the roll stays the strategy's decision. The
settlement is Yahoo's close of the contract (ESZ26.CME), which matched the
prices of CME's 15:00 Chicago settlement window rather than the last trade.
Yahoo serves a contract only while it is listed: there is no history of
expired contracts, and the table builds it from the first run on. No open
interest, and the latest session's volume is sometimes the previous one
repeated. CME's own files cannot be fetched by a script under its terms.
`refdata.dataset_coverage` has its last day as a whole and per root,
`index-futures-daily:MES`: when one root is late, only its own row says so.
A run that does not get the last NYSE session for any contract fails (#164): Yahoo
answered nothing to a short window on 31 December 2026, so the lookback is 15 days.

`final-settlements` is the cash settlement value of each expired index
derivative series family, `refdata.final_settlements (trading_class, expiry,
value)`, as quant-trading reads it: the SOQ for SPX monthlies, for the SPXO
expiries listed in `refdata.contracts` (#139) and for ES,
MES, RTY and M2K quarterlies, the official close for SPXW and XSP (every
trading day since 2022-05-16), from Cboe's published index histories; for NQ
and MNQ quarterlies the Nasdaq-100 SOQ, Nasdaq's `XQO` read from FRED
(`NASDAQXQO`, since 2009). A value is written only when the file has it for
that exact trading day and it is plausible; otherwise no row, and
quant-trading stops the day.
The rules are in the module's docstring. The choice of a source for an option
chain history is [`option-history.md`](option-history.md).

`cboe-strategy-indices` stores the daily closing levels of Cboe's PutWrite (PUT)
and BuyWrite (BXM) indices, the benchmarks of quant-backtest's option
strategies, as published, with the address read in `source`. Cboe's free files
are daily **from 2002-03-22 for BXM and 2007-01-03 for PUT**, not from the late
1980s: PUT's seven isolated earlier levels are not stored. Both are total return
indices.

`borrow-fees` stores what Interactive Brokers asks to lend each S&P 500 member,
from its public file of shortable stocks: the fee and the rebate in percent per
year, and the shares available, one row per member and session. `date` is
the first session that opens after the file was written, so a row may be read
for a decision at that open. A NULL fee has a `status` that says why: only
`no_supply` means that the stock cannot be borrowed; `not_covered` and
`fee_unpublished` do not. **There is no history**: the file is the present, a day
not collected is lost, and the table starts with the first run (500 rows a day,
some 20 MB a year). The longer free histories looked for do not exist: FINRA's
public loan data (SLATE) is due on 2029-03-29 (#91).

### The option chain history (`options.chain_history`, #51)

End-of-day option chains of several sources in one table, for the
option-strategy backtests (quant-backtest B18). The contract is identified as
in `options.chain_snapshot`, `(date, ticker, expiry, root, option_type,
strike)`, with the same conventions (`^SPX` with the roots `SPX` and
`SPXW`, `^XSP`, an ETF's root its ticker), **plus the source**: where two
sources cover a day, both are kept, and choosing between them is the
consumer's decision. The primary key is `(source, date, ticker, expiry, root,
option_type, strike)`, and a load replaces one `(source, date, ticker)` as a
whole (snapshot mode).

| Source value | Loaded by | Tickers | Period | Quote time |
|---|---|---|---|---|
| `thetadata` | `chain-history-thetadata` (backfill files of #50), then `options-chain-thetadata` every session (#62) | ^SPX (SPX, SPXW), ^XSP, SPY, QQQ, IWM; MSFT (daily source only) | from 2023-06-01 | 17:15 New York report: last NBBO by then |
| `optionsdx` | `chain-history-optionsdx` | ^SPX, SPY, QQQ (`OPTIONSDX_UNDERLYINGS`) | 2010 (QQQ 2012) to 2023 | 16:00 New York |
| `github-mirror` | `chain-history-github-mirror` | SPY, QQQ, IWM | 2008 (QQQ 2011) to 2025-12 | the close, said by its README; not stored |

Columns: `bid`, `ask`, `bid_size`, `ask_size`, `last_price`, `volume`,
`open_interest` (the mirror only), `underlying_price` (OptionsDX's
`UNDERLYING_LAST`, the mirror's close of the day; none in ThetaData's
report), `quote_time` and `last_trade_date` (ThetaData only; NULL when the
contract did not trade that day). NULL is what a source does not give; a zero
is a zero the source gave (a missing bid). Vendor implied vols and Greeks are
not stored: the mirror's are unusable, and `options-chain-iv` is to compute
one method across sources.

- **SPX roots in OptionsDX.** Its files have no root. A monthly dated on its
  last trading day (the Thursday, until mid-2016) is stored as `SPX` at its
  settlement Friday. From late 2016 the third-Friday expiry has one row per
  strike, and its rows quoted before that Friday are the AM monthly's: they
  match ThetaData's SPX, not its SPXW, wherever both exist (2023), and their
  near-expiry variance sits where an AM expiry's does on the PM weeklies'
  curve. They are stored as `SPX` (#73), except in eight months where that
  test is not clear-cut, on the expiry day itself, and in the two months
  whose expiry is a Thursday. The Thursday next to the third Friday is the
  SPXW weekly from 2022. What is left, and any expiry dated a non-session
  day, is stored with the root `SPX/SPXW`: ambiguous, kept rather than
  guessed. Every other expiry is `SPXW`. The rule and its evidence are in
  `chain_history_optionsdx.py`.
- **Non-session days** are dropped at load (the mirror's 2024-01-15), and
  logged.
- **Load registry**: `options.chain_history_loads (source, date, ticker,
  origin, row_count, loaded_at)`, one row per stored `(source, date,
  ticker)`, written in the same transaction as the rows. `origin` names the
  file (or month of a file) with its fingerprint and the loader's version; a
  loader skips what is registered, so a stopped load resumes, and a changed
  file is read again. To force a reload, delete the loader's registry rows:
  `DELETE FROM options.chain_history_loads WHERE source = 'optionsdx'`.
  With files (below), readers refuse the sessions so deleted until the reload.
- **Files.** With `OPTION_STORE` other than `postgres`, the rows of this table and
  of `chain_history_iv` also go to Parquet files, or only there, and the
  registries stay here: [`option-parquet.md`](option-parquet.md).
- **Acceptance checks** (#50, #51): `scripts/check_chain_history.py` counts,
  per source and ticker, the sessions missing, the crossed quotes, the strikes
  off the listed grid, the monthly expiries quoted under both SPX and SPXW, and the days whose
  put-call parity is violated beyond the spread
  (`data_ingest/options/history_checks.py`), on the files or, with `--db`,
  on the stored rows. On the American ETF options, parity is fitted on the
  strikes at or below the forward only: above it, the early exercise premium
  of the in-the-money puts bends C - P beyond SPY's tight spreads, which
  flagged 7.7 % of ThetaData's SPY days as violating (#74).
- **Files**: `THETADATA_DIR`, `OPTIONSDX_DIR` and `OPTIONS_DATASET_HIST_DIR`
  (default `~/data/thetadata`, `~/data/optionsdx`,
  `~/data/options-dataset-hist`); OptionsDX's archives are read through the
  `7z` program.

**`options-chain-thetadata`, every session (#62).** It asks the Theta
Terminal (docs/operations.md, "ThetaData") for each session after the last
one stored for `thetadata`, the morning after (the free account's delay),
and writes it with the backfill loader's parser: the backfill and the daily
rows are one series. Yahoo's `options.chain_snapshot` goes on next to it:
on the ETF options both are the same closing NBBO; on the index options
ThetaData's chains are fuller and their parity tighter (#62). A session the
terminal has no data for is not written and fails the run.

**Implied vols of the history: `options-chain-history-iv` (#51, part 2).**
The quantities of `options.chain_iv`, by the same function and the same
`METHOD_VERSION`, on the chains of `options.chain_history`, into
`options.chain_history_iv`, `chain_history_iv_expiries`,
`chain_history_iv_dividends` (the dividend schedules of the ETFs' forwards)
and `chain_history_iv_loads`. They have the columns of their `chain_iv`
counterparts, plus `source` at the head of every key, so each `(source,
date)` is its own computation. The load row's `input_loaded_at` is the
`chain_history_loads.loaded_at` it read, and `curve_input_source` the source
whose ^SPX chain gave the curve. Scope: ^SPX, SPY, QQQ, IWM and MSFT wherever a
source has them (`SCOPE`). Differences from the snapshot:

- the curve comes from the chain's own ^SPX; the GitHub mirror, which has no
  index options, takes the same session's ^SPX chain of ThetaData, else
  OptionsDX, else FRED (2008-2009, `rate_fallback`; the rates public at the
  session's close, #131);
- an ETF's spot is its close as quoted, from `prices.raw_daily`
  (`prices.sp500_daily` is adjusted for the dividends paid since);
- `ttm` is counted from the 16:00 close whatever the source's quote time;
- OptionsDX's `SPX/SPXW` expiries are rejected as `unknown_root`;
- the `stale` bit is never set;
- **a session that fails the `spot_mismatch` check is kept** (#113), every
  ^SPX quote flagged 1024, its expiries accepted or rejected on their own
  parity.

**Sessions of another moment than the close.** On 27 `(source, session)`
of ^SPX, 10 of OptionsDX and 17 of ThetaData, the chain puts the index 50 to
234 bp from the stored 16:00 close: ThetaData's report is of 17:15 New York,
after the earnings and the headlines (2025-04-02, −234 bp, the tariffs). None
of the gaps is the session's return with its sign changed, which a chain of the
previous day would give. They are mostly violent sessions, so dropping them,
as version 6 did, biased any study of crises. The forwards and the vols are
the chain's own and do not use the close; **a delta or a P&L that mixes them
with the close does**. `chain_history_iv_loads.spot_gap_bp` holds the gap of
every ^SPX session, the median of ln(F·DF/S) over the accepted expiries up to
30 days: the index at the chain's moment is S·exp(gap / 10⁴) (less a few
basis points of dividends, the usual gap being −4 to −8 bp). Expiries
of these sessions are `accepted` in `chain_history_iv_expiries`: a consumer
that wants the close to be the chain's filters on `spot_gap_bp`.

Manual: `ingest run options-chain-history-iv --since A --until B` computes the
days of the window not yet computed, reloaded since, or of another method
version, so a stopped backfill resumes; `--full` recomputes everything and
`--dry-run` lists the days without computing them. When only the European
method changed, ^SPX alone is recomputed. A recomputation deletes and inserts
its rows (in Postgres; with `OPTION_STORE=files` it rewrites the months' files, and there is
nothing to `VACUUM`): run it a year at a time with a `VACUUM options.chain_history_iv`
after each, and the table reuses the space instead of growing by its size (the commands of the
recompute, version 10 included: [`short-end-curve.md`](short-end-curve.md)). Before
the computation was compiled (28 December 2026, `options/_kernels.py`), an ^SPX
day took 0.5 to 2.5 s on the development server and an ETF day 7 to 55 s, most of it
in the tree; `scripts/profile_chain_iv.py` says what each stage takes now. `CHAIN_HISTORY_IV_WORKERS=n` computes and writes n days at once in worker
processes (one by default), with the same numbers.
