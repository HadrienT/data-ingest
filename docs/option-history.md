# A history of option chains: the options

Decision document for data-ingest#44, part 2. **Nothing is decided here: the
maintainer decides.** Prices and coverage were read on 11 December 2026,
mostly from vendor pages through search results, and several sources
disagree; each figure says where it comes from, and what could not be
verified is said. Check the vendor's own page before paying.

## The need

`options.chain_snapshot` starts in October 2026 and cannot be backfilled:
yfinance serves only today's chain. An option strategy cannot be backtested
on real chains before several years exist (quant-backtest#15), which blocks
quant-trading lots T4 and T5 beyond pipeline tests. What a backtest needs,
at least: SPX and SPXW (AM and PM roots kept apart), every strike and
expiry, bid and ask (not only trades), the underlying at the same moment,
one snapshot a day near the close, over years. Intraday is a plus, not the
need.

## The options

| Option | Coverage | History | Cost (as read) | Licence |
|---|---|---|---|---|
| **Cboe DataShop, Option EOD Summary** | Every OPRA option, from Cboe; per symbol or full market. Bid/ask, OHLC, volume, open interest at 15:45 ET and at the close; IV and Greeks at 15:45 as an add-on | From January 2012 | $25 a symbol a month, $35 with the calculations (Cboe's product page); full market about $50 a trading day, capped at $300 a month (a third-party page, unverified). Index bid/ask of ^SPX itself needs a Cboe index licence from $1k a month | Cboe's subscriber terms; an academic discount exists |
| **OptionMetrics IvyDB US** (via WRDS) | Every US-listed equity and index option, end of day: best bid/ask, volume, open interest, IV and Greeks | From January 1996 | Through an institution's WRDS subscription only; no individual price | Academic use under the institution's licence; no redistribution, likely not for a personal trading system |
| **ORATS, near end of day** | About 6,000 symbols, full chains snapped 14 minutes before the close, with Greeks and IVs | From 2007 (2-minute snapshots from 2015, 1-minute from August 2020) | $599 one-off for the history and $99 a month after, on one ORATS page; $2,000 one-off on another. To be asked | ORATS terms. Their pages say they do not supply the index level itself: to be checked for SPX |
| **Databento, OPRA.PILLAR** | All 18 US option exchanges: trades, OHLCV, statistics, definitions, CBBO-1m; tick data | From April 2013 (extended in May 2025; the first launch started March 2023) | Pay per GB of history, no monthly fee; or subscriptions from $199 a month with up to 10 years (Databento's announcement). A per-GB OPRA rate of $280 was quoted by a third party, unverified | Databento's licence, by use; non-display use for one's own trading is the usual case |
| **ThetaData** | US options, tick and end of day, via a local terminal | Plans quoted as 4, 8 and 12 years by one source, 6, 10 and 14 by another | $40, $80, $160 a month ($32, $64, $128 billed yearly); a free tier with about a year of end of day | Individual plans exclude business use and redistribution |
| **Massive (formerly Polygon.io)** | US options: bars and trades; quotes on the higher plans only | Bars and trades from June 2014, quotes from March 2022 (Massive's knowledge base) | $29 to $199 a month for individuals; quotes from Options Advanced ($199) | Individual plans for personal use |
| **Record IBKR quotes from now** | What quant-trading's account can subscribe to: OPRA top of book | None: starts the day it starts, like `options-chain-snapshot` | OPRA top of book quoted at $1.50 a month for a non-professional (IBKR pricing page; a second figure of $20 on that line was not understood). Expired options are not served by IBKR's historical API | IBKR's market data terms: for the subscriber's own use |

## What each one gives the need

- **Bid and ask, end of day, SPX and SPXW, many years**: Cboe DataShop
  (2012), OptionMetrics (1996), ORATS (2007). The others give trades and
  bars over the long history and quotes over a shorter one (Massive), or are
  priced per byte of tick data, which an end-of-day need does not use
  (Databento).
- **The underlying at the same moment**: Cboe's 15:45 snapshot has the
  underlying price on the same row; SPX index bid/ask is an extra licence,
  but SPX's level is what the parity of `options-chain-iv` needs, not its
  bid/ask. ORATS's index level is to be checked.
- **Coherence with what is recorded from now**: `options-chain-snapshot`
  captures at 16:20 New York (Yahoo, last quotes of the day). A history
  snapped at 15:45 (Cboe) or 15:46 (ORATS) is not the same moment: a
  backtest crossing the junction mixes two snapshot times, which shows in
  the stale-quote rules more than in the prices.

## Recommendation

**Cboe DataShop's Option EOD Summary, for SPX (SPX and SPXW roots come
together) and the few names a strategy trades, per symbol, from 2012.** It
is the exchange's own data, it has quotes and the underlying in one row, at
a fixed time, it starts early enough for a dozen years of SPX, and it is
priced per symbol, so the cost grows with what is used. Bought as a
historical file once, then not renewed: `options-chain-snapshot` keeps the
history going from October 2026.

If an academic WRDS access is available, **OptionMetrics** is the reference
and goes back to 1996, but its licence is unlikely to cover a personal
trading system: to be asked to the institution before using it for
quant-trading. **ThetaData** is the cheap fallback for research when
licensing is not a concern; **Databento** the one to choose if intraday
quotes become the need.

Recording IBKR quotes from now does not answer the question (it adds no
past), but is worth doing anyway once quant-trading runs: it is the data a
live strategy actually sees.

## Not verified

- Every price above, apart from Cboe's per-symbol price read on its product
  page, comes from search summaries of vendor or third-party pages; some
  disagree with each other (ORATS, ThetaData's depth, Massive's depth).
- Whether Cboe DataShop's licence allows storing the files in this
  repository's database for one person's research and paper trading: very
  likely, not read.
- Whether ORATS supplies the SPX level.

## Sources

- Cboe DataShop, Option EOD Summary: https://datashop.cboe.com/option-eod-summary
- Cboe DataShop, academic discount: https://datashop.cboe.com/academic-discount
- OptionMetrics on WRDS: https://wrds-www.wharton.upenn.edu/pages/about/data-vendors/optionmetrics/
- ORATS near end-of-day history: https://orats.com/near-eod-data
- Databento, OPRA history from 2013: https://databento.com/blog/opra-improvements-coming-soon ; dataset: https://databento.com/datasets/OPRA.PILLAR
- Massive, history depth: https://massive.com/knowledge-base/article/how-much-historical-stock-data-does-massive-have
- ThetaData prices (third party): https://optionsstack.com/tools/thetadata/
- IBKR market data pricing: https://www.interactivebrokers.com/en/pricing/research-news-marketdata.php ; API limits: https://www.interactivebrokers.com/docs/tws-api/doc/md/market-data-limitations
