# The short end of the SPX parity curve (#111)

Diagnosis and proposal, 23 December 2026. **Nothing in the method is changed:
the maintainer decides.** The rate the curve gives below its first node jumps
from one session to the next. DF is the discount factor, in bp of −ln DF.

## In short

**Why it jumps**

- **Most of it is the measure, not the market.** The rate is the slope of `C − P`
  in the strike divided by the maturity. The slope's error is 4 to 8 bp of DF at
  nearly every maturity (one 0.05 tick between the low and the high strikes is 5
  to 7), so on the rate it is worth 1 / T: 90 to 160 bp at 14 to 21 days.
- **The rule that picks the first node does not see it.** The fit's standard
  error assumes independent errors and is 2.4 to 5.4 times too small.
- **One part is systematic, the settlement lag**: from a Monday-to-Thursday
  session to a Friday expiry the payments are two days further apart than T
  says, 64 bp of rate at 14 days when rates are at 4.5 %.

**What to decide**

1. **Count the discounting of ^SPX and ^XSP from payment to payment.**
   Recommended. Not for the ETFs, whose rule was another one until May 2024.
2. **Smooth the short end, by the smallest change: `NODE_MAX_RATE_SE` from 25 to
   10 bp**, after decision 1. A fitted line is quieter and does better on
   ThetaData, but it is new code whose gain is mostly smoothing. **No candidate
   passes the bias test everywhere, today's curve included**, and the 10 bp rule
   was tried after the comparison, so the criterion set beforehand does not cover
   it: confirm it on sessions not used here before storing anything.
3. **No overnight anchor** (the issue's proposal). Alone it hardly helps, since the
   noisy first node stays; with a stricter node it is 1 to 3 bp of DF too low.
4. Until then, `implied_rate` under two months is not a rate to read.

## Size

Rate of the shortest expiry (`implied_rate`), ^SPX, session to session, in bp.
Three points are rare (under 1 % of the sessions):

| | Sessions | Median change | 95 % | Above 100 bp | Overnight rate, median |
|---|---|---|---|---|---|
| OptionsDX 2010-2018 | 2,238 | 41 | 137 | 12 % | 0 |
| OptionsDX 2019-2023 | 1,227 | 39 | 127 | 10 % | 0 |
| ThetaData 2023-2026 | 886 | 54 | 201 | 24 % | 1 |

Consecutive changes are correlated at −0.44 to −0.50, and the variance of a 20-day
change is 5 to 6 % of 20 daily ones: white noise gives −0.5 and 5 %, a rate that
wanders 0 and 100 %. On average the short end is 30 to 40 bp above the overnight
rate, the order of the box rate's spread over Treasuries (van Binsbergen, Diamond
and Grotteria 2022, accepted version p. 4: 40 bp, 65 below three months).

## Causes

| Candidate | What it predicts | What is observed | Verdict |
|---|---|---|---|
| Sensitivity, dr = dDF / (T DF) | An error on DF independent of T | Realised error of the free DF: 4.3 to 4.6 bp from 2 to 45 days (ThetaData); 13 to 7 (OptionsDX 2010-2018), 8 to 5 (2019-2023) | **Main cause** |
| Errors shared by the strikes | Standard error too small; one error for the session | Realised / stated 3.4 to 5.4 (ThetaData), 2.4 to 3.0 (OptionsDX). Two expiries of a session correlated at 0.30 to 0.44 | **Why the bad node is accepted** |
| Near and far strikes quoted at different instants | Both wings off the near strikes' line by the *same* amount | Level 0.6 to 1.3 bp of the index, tilt 0.2 to 0.6. A level of their own for the far strikes cuts the DF error by 16 % (ThetaData), 3 and 22 % (OptionsDX) | **Contributes**, inferred |
| Settlement lag | A coefficient of 1 on r × extra days | 1.00 (0.04) on ThetaData, 1.06 (0.07) on OptionsDX 2019-2023, sessions above 2 %. Nothing readable in 2010-2018: −0.05 (0.59), 70 sessions | **Confirmed**; 13 % of the variance of ThetaData's changes * |
| Another node each day | Smaller moves when the node stays | Median 33, 33, 41 bp with the same expiry, 43, 39, 57 with another (periods as above) * | Secondary |
| A real move of the box rate | Two vendors move together | Errors of the two vendors on one expiry and session: rank correlation 0.12. They quote 75 minutes apart (16:00 and 17:15): a shared move is 47 bp of rate at most at 14 to 30 days (95 %; estimate 34, 1.9 standard errors from zero) * | **Bounded, not excluded** |
| Quarter and year ends | A jump of −ln DF across the date | −0.6 to +0.3 bp of DF * | Rejected |
| T wrong by a day | An error proportional to r | As much noise in 2012-2016, near zero rates, as in 2024 * | Rejected, but for the lag |
| AM / PM settlement | 6.5 hours of r: 0.3 bp of DF at 4.5 % | 4 to 8 bp | Rejected |
| American roots mixed in | A tilt growing with T | Only ^SPX and ^XSP, European, feed the fits | Rejected |
| Strike range, weights | Another choice is quieter | 3 % band: 1.3 to 2.2 times noisier. 20 % band: −16 to +4 %. Equal weights: +4 to +21 % | Rejected |
| Tick rounding | 0.1 bp of DF (synthetic) * | 4 to 8 bp | Rejected |

\* One-off computation of the study, not printed by the script.

**Settlement of the index options.** The premium "is finalized the next trading
day" (Options Industry Council, [July 2024](https://www.optionseducation.org/news/understanding-t-1-conversion));
before 2024 only the quotes date it. The exercise "will result in delivery of cash
on the business day following expiration" (Cboe's specification of SPXO, a root
still rejected here, #130). OCC's rulebook says the same of cash-settled options
according to a search extract the reviewer saw; its site refuses automated
reading. The lag is +2 days from a Monday-to-Thursday session to a Friday expiry, 0
from Friday to Friday, −2 from Friday to a Monday-to-Thursday expiry. On ThetaData
the short end is 7 bp *below* the overnight rate on Fridays and 39 above on other
days; counted from payment to payment, 17 and 21 above. *

**The ETFs differ.** Until 28 May 2024 physically settled options were delivered
on the *second* business day after exercise, since then on the first (OCC Rule
903; [SR-OCC-2024-002](https://www.govinfo.gov/content/pkg/FR-2024-01-25/pdf/2024-01385.pdf),
[approval](https://www.govinfo.gov/content/pkg/FR-2024-03-14/pdf/2024-05368.pdf)):
the index's rule is a business day short for them before that date, and their stock
leg has a cycle of its own. Read from the texts, not measured.

**The literature does not read so short a rate from one snapshot.** Van
Binsbergen, Diamond and Grotteria ("Risk-Free Interest Rates", JFE 143(1)) take
the day's median of fits made every minute; their standard error (§2.6, eq. 13)
has the same 1 / T and assumes uncorrelated errors too. Diamond and Van Tassel
(2021, p. 11) also take daily medians of minute fits, from three months on.

## The remedies compared

**Criterion**, committed (ad97290) before any remedy was computed: judged on
quotes the curve has not seen, the same expiry's own parity in other sessions of
the vendor and in the other vendor's chain. (1) Mean squared error, in bp of DF;
(2) no bias, since a curve pulled towards SOFR would look quiet; (3) noise, to
break a tie only; (4) constants chosen on OptionsDX 2010-2018.

**Departures from it.** The sessions are one week before and after, not adjacent:
same weekday, so neither day count is favoured (adjacent sessions with the same
lag agree *). Errors are cut at 30 bp of DF (the ranking holds without the cut *).
Each curve's own error was added. Noise is given at 14 days only, and not against
the one-month Treasury. **The last three curves were added after the comparison.**

**Curves.** *today*: flat below the first node. *anchor*: the last overnight rate
published before the session, at one day, interpolated to today's first node.
*strict*: today's rules with a realistic error, twice the standard error and a
floor of 6.5 bp of DF, flat below. *line*: under a year, zero rate = overnight + b
+ c T, fitted on every expiry weighted by that error; b is free. *10 bp* and *90
days*: today's code with `NODE_MAX_RATE_SE` at 10 bp instead of 25, or
`NODE_MIN_TTM` at 90 days instead of 14. *mean*: one rate, the weighted mean under
six months. *paid*: T counted from payment to payment.

Squared error less today's, targets of 1.5 to 60 days (negative is better;
standard error by session in brackets). DX: OptionsDX, TD: ThetaData. The last two
columns are against the other vendor's quotes of the same 147 sessions, June to
December 2023. Standard error of the biases: 0.13 to 0.17, then 0.3 and 0.6.

| Curve | DX 2010-18 | DX 2019-23 | TD 2023-26 | DX 2022 alone | Bias, first three | DX curve, TD quotes; bias | TD curve, DX quotes; bias |
|---|---|---|---|---|---|---|---|
| today (its squared error) | 130.5 | 97.6 | 86.1 | 101.0 | −1.0, −0.2, +0.4 | 50.1; +1.3 | 103.9; −1.0 |
| anchor | −0.3 (0.5) | −0.9 (0.3) | −1.2 (0.2) | −1.0 (1.0) | −1.8, −0.8, +0.2 | −1.4 (0.3); +1.0 | −0.2 (0.2); −1.0 |
| strict | −10.3 (0.9) | −0.8 (0.8) | −6.7 (1.1) | +8.0 (2.0) | −0.7, +0.1, +0.2 | −3.7 (1.3); +1.3 | −0.5 (2.0); +0.1 |
| strict + anchor | −2.3 (1.1) | −0.9 (0.8) | −6.4 (1.1) | −0.9 (1.6) | −3.4, −2.0, −1.2 | −5.9 (1.5); −0.2 | +0.3 (1.9); −1.3 |
| line | −8.4 (0.7) | −2.6 (0.6) | −6.6 (1.0) | +1.9 (1.3) | −1.0, +0.1, +0.6 | −2.8 (1.1); +1.8 | −1.6 (2.0); +0.4 |
| 10 bp | −9.2 (0.9) | −2.0 (0.7) | −3.9 (0.9) | +2.5 (1.5) | −0.9, 0.0, +1.0 | −2.8 (1.2); +1.5 | −1.5 (1.6); −0.2 |
| today, paid | +0.8 (0.3) | −0.8 (0.3) | −1.8 (0.4) | −1.3 (0.5) | −0.9, −0.4, +0.2 | −4.6 (0.9); +0.6 | −2.6 (0.7); −1.0 |
| anchor, paid | −0.1 (0.5) | −1.7 (0.4) | −2.9 (0.4) | −2.0 (1.2) | −1.7, −0.9, +0.1 | −5.6 (1.0); +0.4 | −2.7 (0.7); −1.1 |
| strict, paid | −10.0 (0.9) | −1.3 (0.8) | −9.0 (1.1) | +8.6 (2.0) | −0.5, +0.2, +0.3 | −6.4 (1.3); +1.1 | −3.8 (1.9); −0.1 |
| strict + anchor, paid | −3.4 (1.1) | −2.4 (0.8) | −9.8 (1.1) | −2.3 (1.6) | −3.2, −1.7, −0.9 | −8.6 (1.5); −0.2 | −3.4 (1.9); −1.2 |
| **line, paid** | −8.3 (0.7) | −3.2 (0.6) | −8.7 (1.0) | +1.4 (1.3) | −0.9, +0.2, +0.5 | −5.7 (1.1); +1.5 | −4.3 (1.7); +0.1 |
| **10 bp, paid** | −8.9 (0.9) | −2.7 (0.8) | −7.1 (0.9) | +1.9 (1.7) | −0.8, −0.2, +0.3 | −7.7 (1.3); +0.7 | −4.6 (1.1); −0.8 |
| 90 days, paid | −8.2 (0.8) | −1.0 (0.8) | −8.7 (1.1) | +7.2 (2.0) | −0.8, +0.2, +0.3 | −6.8 (1.3); +1.0 | −4.0 (1.8); −0.2 |
| mean, paid | −9.6 (0.8) | −2.1 (0.7) | −8.7 (1.1) | +8.2 (2.0) | −0.6, +0.3, +0.1 | −6.8 (1.3); +1.1 | −3.6 (1.8); −0.2 |

The curve's own error at 14 to 30 days, bp of rate, without the targets' noise (90 %
interval, blocks of 21 sessions), and the sd of its 14-day rate's daily change:

| Curve | DX 2010-18 | DX 2019-23 | TD 2023-26 | Daily change |
|---|---|---|---|---|
| today | 56 [39, 69] | 56 [46, 65] | 57 [45, 67] | 72, 63, 93 |
| strict, paid | 35 [−18, 53] | 46 [34, 55] | 18 [−23, 35] | 26, 22, 18 |
| line, paid | 41 [15, 56] | 43 [30, 52] | 19 [−24, 36] | 49, 29, 25 |
| 10 bp, paid | 38 [−10, 56] | 42 [28, 51] | 30 [−6, 44] | 36, 31, 42 |
| mean, paid | 37 [−11, 53] | 44 [32, 54] | 17 [−24, 35] | 37, 18, 18 |

- **Smoothing is what helps, not the line.** On ThetaData every smoother with the
  paid count goes from 57 to under 36, or 44 for the 10 bp rule. The paid count
  alone makes 4.6 of the line's 5.7 on ThetaData's quotes of 2023.
- **The 10 bp rule against the line**, both paid: −0.2 (0.5), +0.5 (0.4), +1.6
  (0.5) on ThetaData, where it is noisier. It needs decision 1: without it, it
  gains 3.9 there, with a bias of 1.0.
- **It leaves sessions without a parity curve**, 96 of 2,238, 44 of 1,227, 1 of 886 *,
  not in its cells. Keep today's curve there, or they fall back on FRED (#131).
- **A long flat end fails when policy rates move fast**: in 2022, *strict*, *90 days*
  and *mean* lose 7 to 9 to today's curve; the line and the 10 bp rule gain nothing.
- **The bias test.** In 2010-2018 every curve is 0.5 to 3.4 bp of DF too low. On
  ThetaData the line is 0.5 (0.2) too high, and 1.5 (0.3) on ThetaData's quotes of
  2023; the 10 bp rule 0.3 (0.2) and 0.7 (0.3). *strict + anchor* is 0.9 to 3.4
  too low, but for those quotes (−0.2).
- **The daily snapshot shows nothing yet**, 15 sessions: 4.10 to 5.64 % stored, 3.84
  to 4.75 for the line, 4.31 to 5.13 for the 10 bp rule. *

## What it costs

- **^SPX and ^XSP vols and forwards: almost nothing.** The forward is refitted at
  the curve's DF: 0.11 bp (95th percentile), and about 0.01 vol point. *
- **ETFs and stocks: a little.** Their forward is a carry at this rate: 2 bp at 14
  to 30 days (median; 7 at the 95th percentile), 0.1 and 0.4 vol point near the
  money, of opposite signs for calls and puts. *
- **Decisions 1 and 2 would move**, under 60 days on ThetaData, `implied_rate` by
  21 to 38 bp (medians by maturity; 77 to 140 at the 95th percentile) and
  `discount` by 0.5 to 2 bp (3 to 8). * With them, by the amounts above, the ETF and
  stock surfaces quant-modeling fits on these vols, the short rate its Pricing page
  derives from `discount`, and the marks and deltas of quant-backtest's options.
- **They need** a second maturity beside the vols' T, which must not change;
  another meaning for `implied_rate` (−ln DF / T); a new `METHOD_VERSION`, and
  `AMERICAN_METHOD_VERSION` with it, as the ETFs' carry moves. By the times of
  [`sources.md`](sources.md), a recompute on one worker is 1 to 3 hours for 4,370
  ^SPX days, 40 to 315 for 20,600 ETF days, and 1.5 for the snapshot.

**Limits.** No quote carries its own time here: the gap between near and far strikes
is inferred from its shape, and 3.5 to 8 bp of DF have no identified cause beyond
it. Six early closes have almost no two-sided index quote (#129).

## Reproducing

`python scripts/measure_short_end.py` with:

    --source optionsdx --until 2018-12-31 --quotes 24
    --source optionsdx --since 2019-01-01 --quotes 24
    --source optionsdx --since 2022-01-01 --until 2022-12-31
    --source thetadata --quotes 12
    --source optionsdx --since 2023-06-01 --against thetadata
    --source thetadata --until 2023-12-31 --against optionsdx
