# Replicated factors: BAB and TSMOM (#69)

AQR publishes its Betting Against Beta and Time Series Momentum factors, but
its terms of use forbid copying them (see "Terms of use" and the AQR
paragraph in [sources.md](sources.md)). These two factors are therefore
**rebuilt here from the papers' published methods**, on data this repository
already holds:

| source | table | paper |
|---|---|---|
| `bab-factor` | `factors.bab` | Frazzini and Pedersen (2014), "Betting against beta", *Journal of Financial Economics* 111(1) |
| `tsmom-factor` | `factors.tsmom` | Moskowitz, Ooi and Pedersen (2012), "Time series momentum", *Journal of Financial Economics* 104(2) |

They are replications, not AQR's series, and they are not compared with
AQR's: the comparison would need a copy of AQR's files. Quality Minus Junk
is not rebuilt: it needs accounting items for every past member of the
index, which `fundamentals.items` does not have yet (#60).

Both are computed from other tables (`inputs`), recomputed whole after each
run of their inputs, and written with UPSERT. Their returns are **decimal**
(0.01 is 1 %), unlike the percent of `factors.french_daily` and
`factors.q_factors`. A `monthly` row is dated on the month's last calendar
day and is written once the month is over; `daily` rows include the month in
progress. The values derive from Yahoo, ECB and FRED data and stay on this
machine, like their inputs.

No look-ahead: the portfolio held over a month is formed from the data up to
the last day of the month before; the risk-free rate of a period is the one
published at its start.

## The risk-free rate

Both use FRED's `DTB3`, the 3-month Treasury bill (secondary market,
discount basis), converted to a bond-equivalent yield and accrued over the
calendar days between two trading days. The papers use the one-month bill;
FRED's (`DTB4WK`) starts in July 2001, after the first prices stored.

## Betting Against Beta (`bab-factor`)

At the last trading day `t` of each month:

1. **Universe**: the S&P 500 members on `t` (`prices.sp500_membership`, point
   in time) with a beta and a quote on `t`.
2. **Beta**: `beta_TS = rho * sigma_i / sigma_m`. The volatilities are the
   standard deviations of one-day log returns over one year (252 days, at
   least 120); the correlation is that of overlapping three-day log returns
   over five years (1260 days, at least 750). Shrunk to
   `0.6 beta_TS + 0.4 * 1`.
3. **Portfolios**: stocks ranked by beta; with `z` the rank and `k = 2 /
   sum|z - mean(z)|`, the high-beta weights are `k (z - mean z)+` and the
   low-beta weights `k (z - mean z)-`, each leg summing to one.
4. **Factor**: `BAB = (r_L - rf) / beta_L - (r_H - rf) / beta_H` over the next
   month, `beta_L` and `beta_H` the legs' weighted betas at `t`.

Stock returns are total returns from `prices.raw_daily`, `prices.dividends`
and `prices.splits` (`s (P_t + D_t) / P_prev - 1`, `_equity_raw_common`). The
first portfolio is formed in early 2003, once 750 days of three-day returns
exist.

**Columns**: `bab`; `low_excess`, `high_excess` (each leg's return over the
bill, before leverage); `beta_low`, `beta_high` (ex-ante); `stocks` (the
universe's size); `formed_on` (`t`).

### Deviations from the paper

| paper | here | why, and the effect |
|---|---|---|
| Every CRSP common stock | S&P 500 members, point in time | the stocks held. Large caps only: their betas are less dispersed and better estimated. |
| All stocks that existed | Today's members and those that left in the last two years | **Survivorship.** Yahoo drops delisted tickers, so the companies that left the index earlier are not priced: about 40 % of the members of 2000 are in the universe, 55 % of those of 2010, more than 95 % from 2025. The early years are a BAB of survivors. |
| CRSP value-weighted market | SPY with its dividends | the S&P 500's total return a portfolio can hold. |
| One-month T-bill | 3-month T-bill (`DTB3`) | see above. |
| CRSP delisting returns | A stock that stops trading mid-month earns nothing for the rest of the month | no delisting returns are stored. |
| Monthly returns only (the paper) | Monthly, plus daily | the daily legs are buy-and-hold over the month and compound to the monthly legs; the daily factor applies the month's constant leverage, so it does not compound exactly to the monthly factor. |
| Clean CRSP corporate actions | Yahoo's | eleven events since 2000 are wrong at the source (`_equity_raw_common`) and are in the returns as given. |

**The shrinkage does not suit this universe.** The paper shrinks the betas
towards one because, across all CRSP stocks, estimated betas are too
dispersed. Among S&P 500 stocks, with three-day correlations over five
years, the unshrunk betas already predict the legs' realised betas well, and
the shrinkage pulls them too close to one: the low-beta leg is levered too
little, the high-beta leg too much, and the factor ends up with a clearly
negative realised market beta instead of one near zero. The stored factor
keeps the paper's `0.6` (`SHRINK_WEIGHT`) to stay a replication of the
method; regress it on the market, or read its CAPM alpha, rather than its
raw mean. Setting `SHRINK_WEIGHT = 1.0` gives a market-neutral variant.

## Time Series Momentum (`tsmom-factor`)

For each instrument, from its daily excess returns:

1. **Ex-ante volatility**: the exponentially weighted variance of daily
   returns with a centre of mass of 60 days (`delta = 60 / 61`), annualised
   with 261, at least 120 returns.
2. **Signal**: the sign of the excess return over the 12 months to the end
   of month `t`; a month with a break in the series (no price for more than
   10 days) has no return and voids the 12 months that contain it.
3. **Position** for month `t + 1`: `sign * 0.40 / sigma_t`.
4. **Factor**: the equal-weighted average of the instruments' returns, by
   asset class and over all of them (`all`, the paper's diversified TSMOM).
   A day's average divides by the number of instruments with a position in
   the month, so an instrument whose market is closed that day counts as
   flat.

### The universe

| asset class | `portfolio` | read from | excess return |
|---|---|---|---|
| `equity` | `sp500`, `nasdaq-composite`, `ftse-100`, `dax`, `cac-40`, `nikkei-225` | `prices.sp500_daily` (`^GSPC`, `^IXIC`, `^FTSE`, `^GDAXI`, `^FCHI`, `^N225`) | the index's price return in its currency |
| `commodity` | `wti-crude`, `brent-crude`, `gold`, `silver`, `copper` | `prices.sp500_daily` (`CL=F`, `BZ=F`, `GC=F`, `SI=F`, `HG=F`) | the continuous series' return |
| `currency` | `aud`, `cad`, `chf`, `eur`, `gbp`, `jpy`, `nok`, `nzd`, `sek` | `fx.ecb_reference_rates`, crossed through the USD rate | the spot return of the currency against the USD |
| `bond` | `ust-2y`, `ust-5y`, `ust-10y`, `ust-30y` | FRED `DGS2`, `DGS5`, `DGS10`, `DGS30` | a par bond bought at yesterday's yield, its coupon accrued and repriced at today's, less the bill |

Starts: the bonds in 1962 to 1977 (the 30-year yield was not published from
2002 to 2006), the currencies in 1999, the indices in 2000, the commodities
in 2000 (Brent 2007). Before 2001 `all` averages two to thirteen
instruments; `instruments` says how many.

**Columns**: an instrument's row has `signal` (+1 or -1), `volatility` (ex
ante, annualised), `position` (signed leverage), `excess_return` (the
instrument's, unlevered) and `tsmom_return` (`position * excess_return`); an
aggregate's has `instruments` and `tsmom_return` only. `formed_on` is the
last day of the month the position was formed in.

### Deviations from the paper

| paper | here | why, and the effect |
|---|---|---|
| 58 futures: 24 commodities, 9 currency forwards, 9 equity index and 13 bond futures | 24 instruments: 5 commodities, 9 currencies, 6 equity indices, 4 US Treasury maturities | the series held. **A thin universe**: one country's bonds, few commodities; less diversification, so a higher volatility of `all` than the paper's. |
| Equity index futures | Price indices | the index's return leaves out the dividend yield less the interest rate a future's return carries; the DAX is a total-return index. |
| Currency forwards | ECB spot reference rates (14:15 CET) | without the interest-rate differential a forward earns (the carry). |
| Bond futures | A constant-maturity par bond repriced at the FRED yield | no roll-down, no cheapest-to-deliver; the yields are the Treasury's interpolated constant-maturity par yields. |
| Commodity futures rolled by the authors | Yahoo's continuous front month | **the roll is a price gap counted as a return**: in contango it flatters a long position, in backwardation a short one. |
| Excess returns financed at the bill | As above for bonds; the other instruments are taken as excess returns already | futures need no financing; the spot and price-index proxies are not exactly that. |
| Monthly returns | Monthly, plus daily | the daily rows hold the month's positions constant; they do not compound exactly to the monthly ones. |
| From 1985 (1965 for some) | From the first 12 months of each series | the early years of `all` are bonds only. |

## Checking the replication

What the papers report and these series should show, without AQR's data:

- BAB: positive CAPM alpha; a realised beta near zero (see the shrinkage
  above for why this one has not); positive loadings on profitability and
  momentum.
- TSMOM: a positive mean on most instruments; strong returns in 2008;
  positive correlation with cross-sectional momentum (UMD); little
  correlation with the market, and a "smile" (convex in the market's
  return).

The statistics measured when the sources were added are in the pull request
that added them (it closes #69).
