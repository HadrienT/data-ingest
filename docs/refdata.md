# Reference data

The schema `refdata` holds what quant-trading reads before trading and never
builds itself (its ADR-011): the exchange calendars, the listed contracts and
their products, and how far every dataset goes. quant-trading reads it
through a read-only role ("Read-only access", below).

| Table | Source | Schedule |
|---|---|---|
| `refdata.exchange_sessions`, `refdata.calendar_coverage` | `exchange-calendars` | `30 5 * * 1` |
| `refdata.products` | `derivative-products` | `0 5 * * 1` |
| `refdata.contracts` | `derivative-contracts` | after `options-chain-snapshot` and `equity-splits` |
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
zone, the deliverable. ES, MES, NQ, MNQ, RTY, M2K futures; SPX, SPXW, SPXO, XSP
options; the equity and ETF options of `options-chain-snapshot`. The values
and where they come from are in `src/data_ingest/sources/_derivatives.py`;
they are tested against the exchanges' specifications.

`contracts`: one row per contract and per version, keyed by quant-trading's
own `Contract.key` (`FUT:CME:MES:USD:20270319`,
`OPT:CBOE:SPXW:USD:20261218:C:6000`, `OPT:SMART:AAPL:USD:20270115:P:252.5`),
with the product's terms, the expiry, the last trading day (the session
before the expiry for the AM-settled SPX and SPXO roots), right, strike, the OSI symbol
(`SPXW  261218C06000000`, IBKR's `localSymbol`) and `origin`:

- `chain`: an option seen in a stored chain, `valid_from` the first snapshot
  that showed it. A strike listed during a session appears after the
  evening's snapshot. A root whose terms are not known (an adjusted AAPL1)
  is left out; once they are, its contracts are read from its first snapshot (SPXO, #130).
  A row whose strike no listed contract can have (`off_grid_strike` of [sources.md](sources.md), #124) is
  left out too.
- `listing-rule`: a quarterly future, expiring the third Friday or the NYSE
  session before it; `valid_from` a year before the expiry, not the day CME
  listed it.

`valid_to` is the expiry, or the day before a split of the underlying
(below). **No two versions of a contract, or of a product,
can be valid on the same day**: an exclusion constraint on the key and
`[valid_from, valid_to]` (extension `btree_gist`).

**No IBKR contract id.** quant-trading reads the `conId` from IBKR's contract
details, builds the contract's key from them and checks it against this
table; a disagreement stops its day. data-ingest opens no IBKR session.

**OCC adjustments** (split, spin-off, special dividend) change the
deliverable, the root (AAPL1) and so the key (`x<multiplier>`). Designed as a
new version: the old key's row closed by `valid_to` the day before the
adjustment, the new key's row from that day, `adjusted_from` naming the old
key. The adjusted versions are not written (#49, below): an adjusted
contract is missing, not wrong. An adjusted root seen in the chains must be
accounted for by a memo, or the run fails.

## OCC adjustments (#49)

### The source: OCC Information Memos

OCC announces every contract adjustment in an **Information Memo**, numbered
(`#47369`), published as a PDF on <https://infomemo.theocc.com/>, searchable
by keyword, title, memo number (`47000..47400` for a range) or posted date
at <https://infomemo.theocc.com/infomemo/search>. OCC publishes no API for
them: the APIs it announces are for clearing members, documented on MyOCC
behind a login. The exchanges post copies of some memos (MIAX's "alert
files", BOX's `BOXOnnMemo*.pdf`), under their own terms, not checked.

**Automated reading is not allowed.** OCC's Website Terms and Conditions
(<https://www.theocc.com/specialpages/legal/terms-and-conditions>, "Updated:
February 5, 2025", read on 2026-12-15 from the Internet Archive's copy of
2026-07-04, since the site refuses a script) cover the Information Memos
(the site's "Services" and "Data") and say, under User Obligations, that the
user will not:

> (j) bypass, circumvent, or attempt to bypass or circumvent any measures
> OCC may use to prevent or restrict access to the Services [...]
> (p) use or launch any automated system, including "robots," "spiders," or
> "offline readers," to access the Services.

and under Proprietary Interests: "The Services and the Data may not be
reproduced, duplicated, copied, sold, resold, or otherwise exploited for any
commercial purpose." Every page of `www.theocc.com` and
`infomemo.theocc.com`, `robots.txt` included, answers a script with a
Cloudflare challenge (HTTP 403, "Just a moment..."): passing it would be the
circumvention (j) forbids. `robots.txt` itself (archived copy of 2026-05-02)
disallows only `/cmsctx/`, but the terms bind regardless. **So no fetcher
was written.** The memos are read by a person in a browser, and what they
state is copied into `_derivatives.OCC_MEMOS`.

### The format of an adjustment memo

A memo is a PDF of a few pages (OCC writes them in Word), with a header and
a "Contract Adjustment" section. From two memos the exchanges republished,
#47369 (Apple 4-for-1 split, 2020) and #45472 (Anadarko into Occidental,
2019):

```
#47369
DATE: JULY 31, 2020
SUBJECT: APPLE INC. - 4 FOR 1 STOCK SPLIT
OPTION SYMBOLS: AAPL/2AAPL
EX-DATE: 8/31/20

CONTRACT ADJUSTMENT
Effective Date:       August 31, 2020
Option Symbols:       AAPL remains AAPL
New Multiplier:       100 (e.g., for premium or strike dollar extensions 1.00 will equal $100)
Contract Multiplier:  4
Strike Divisor:       4
New Deliverable
Per Contract:         100 Apple Inc. (AAPL) Common Shares
CUSIP:                037833100
Old Strike  New Strike
75.00       18.75
...
```

```
#45472
SUBJECT: ANADARKO PETROLEUM CORPORATION – CONTRACT ADJUSTMENT
OPTION SYMBOLS: APC/1APC/2APC
NEW SYMBOLS: OXY1/1OXY1/2OXY1
OPTION SYMBOLS: APC changes to OXY1 ...
STRIKE DIVISOR: 1
CONTRACTS MULTIPLIER: 1
NEW MULTIPLIER: 100 (e.g., a premium of 1.50 yields $150; a strike of 75 yields $7,500.00)
NEW DELIVERABLE PER CONTRACT: 1) 29 Occidental Petroleum Corporation (OXY) Common Shares
                              2) Cash in lieu of 0.34 fractional OXY shares
                              3) $5,900.00 Cash ($59.00 x 100)
PRICING: OXY1 = 0.2934 (OXY) + 59.00
DELAYED SETTLEMENT: ...
```

So a memo gives: its number and date, the event, the old and new roots
("X remains X", "X changes to Y1"), the effective date (usually the
ex-date), the **New Multiplier** (the dollars per point of premium and
strike, 100 in both memos), the **Contract Multiplier** and **Strike
Divisor** (a 4-for-1 split: four times the contracts, strikes divided by
four, the root unchanged), the **deliverable per contract** (shares of one
or more securities, cash, cash in lieu of fractions), sometimes a table of
old and new strikes, and the pricing formula of the adjusted underlying. The
same memo also adjusts the single-stock futures (`APC1D changes to APC2D`).

### What can be wrong

- **A memo is not final.** Its disclaimer: "Adjustment decisions are based
  on information available at the time and are subject to change". A
  change comes as a later memo with its own number, and the cash in lieu of
  fractions is determined after the effective date (#45472's "delayed
  settlement"). A memo copied once can be superseded.
- **The text is not a schema.** The labels change between memos ("Effective
  Date:" against "DATE:", "Contract Multiplier" against "CONTRACTS
  MULTIPLIER"), the deliverable is free text, the strike table spans pages.
  A parser of it would have to refuse anything it does not recognise, never
  guess.
- **The adjusted contract's multiplier, as IBKR reports it, is not written
  in the memo.** The memo's "New Multiplier" stays 100 when the deliverable
  becomes 150 shares or 29 shares plus cash; how quant-trading's key encodes
  that (`x<multiplier>`, from IBKR's contract details) has to be agreed
  before the adjusted rows are written.
- **An adjustment that keeps the root** (a whole-number split: AAPL stays
  AAPL, strikes divided by four) has no digit to see: it is read from
  `prices.splits` (#61, below). Yahoo gives a split on its effective date, so
  during that session the old strikes still read as listed, until the
  evening's run.
- **The chains may not show an adjusted root at all.** Yahoo lists the roots
  it lists; an adjusted root missing from its chains is never checked.

### What is done, and what is not

- **The check.** `derivative-contracts` looks at the roots of the chains of
  its window. A root with a digit (OCC's mark of an adjusted series: AAPL1,
  2AAPL, OXY1; no standard option root of the chains has one) must be named by a memo in
  `_derivatives.OCC_MEMOS` (number, roots, effective date, subject), with an
  effective date no later than the day the root was first seen. Otherwise
  the run fails, after the other contracts are written, naming each root and
  why: the Airflow task turns red the day the adjustment reaches the chains.
  To clear it, read the memo on infomemo.theocc.com and add it to
  `OCC_MEMOS`. The chains of 2026-09-12 to 2026-12-14 hold no adjusted root
  (their roots: the tickers, SPX, SPXW, SPXO, XSP), so the list is empty.
- **Splits** (#61). On each split of an option class in `prices.splits`, the
  versions open the day before are closed on it (`valid_to`), and what the
  chains show from the effective date starts new versions, under the same key
  when a strike comes back (400 divided by four is the new 100). A split
  learnt late is applied from its date. A ratio that is not a whole number
  (3-for-2, a reverse split, a spin-off) moves the old contracts to an
  adjusted root: they are closed too, and the run fails while the split is in
  its window, until a memo of that effective date is in `OCC_MEMOS`.
- **Not done: the adjusted versions.** A memo in `OCC_MEMOS` accounts for a
  root; its contracts are still left out. Writing them (the old key closed,
  the new one with `adjusted_from` and the deliverable) needs the
  deliverable copied from the memo and the multiplier convention agreed with
  quant-trading (above), and is left to a decision: copy the terms by hand
  as the products are, or read the memos from a source whose terms allow it.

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
future table of `refdata`), once, as the role the sources write with.

quant-trading also reads the settlements its futures decisions rest on and
the rates, dividends and vols its option book is valued with. A second script,
run after the first,

```bash
docker exec -i data-ingest-postgres \
  psql -U dataingest -d dataingest -v ON_ERROR_STOP=1 -1 < scripts/trading_roles.sql
```

creates the group `trading_reader`, a member of `refdata_reader` that can also
SELECT from `prices.index_futures_daily`, `options.chain_iv`,
`options.chain_iv_loads`, `options.chain_iv_expiries` and
`options.chain_iv_dividends` (#65). The other tables of those two schemas,
present and future, stay closed to it.

The login quant-trading uses is created out of band, so its password is never
in a file. `\password` asks for it without showing it, and sends it hashed:

```
$ docker exec -it data-ingest-postgres psql -U dataingest -d dataingest
dataingest=# CREATE ROLE quant_trading LOGIN IN ROLE trading_reader;
dataingest=# \password quant_trading
```
