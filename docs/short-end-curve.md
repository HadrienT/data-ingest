# The short end of the SPX parity curve (#111)

Diagnosis and proposal, 23 December 2026. **Nothing in the method is changed:
the maintainer decides.** The rate the curve gives below its first node jumps
from one session to the next. Why, what it costs, and the remedies compared.

## In short

- **The market's short rate does not jump; the measure does.** The rate is the
  slope of `C − P` in the strike, divided by the maturity. The error on the
  discount factor (DF) is 4 to 8 bp at nearly every maturity, so on the rate it
  is worth 1 / T: 90 to 160 bp at 14 to 21 days.
- **A few cents are enough.** 5 to 7 bp of DF is one 0.05 tick between the low
  and the high strikes.
- **The rule that picks the first node does not see it.** The fit's standard
  error assumes independent errors and is 2.4 to 5.4 times too small, so a
  17-day expiry passes for a rate known to 25 bp.
- **One part is systematic: the settlement lag.** From a Monday-to-Thursday
  session to a Friday expiry, the cash flows are two days further apart than T
  says: 64 bp of rate at 14 days when rates are at 4.5 %.
- **An overnight anchor alone does not cure it**: the noisy first node stays.

## Size

Rate of the shortest expiry (`implied_rate`), ^SPX, from one session to the
next, in bp. Three points are rare (under 1 % of the sessions):

| | Sessions | Median change | 95 % | Above 100 bp | Overnight rate, median |
|---|---|---|---|---|---|
| OptionsDX 2010-2018 | 2,238 | 41 | 137 | 12 % | 0 |
| OptionsDX 2019-2023 | 1,227 | 39 | 127 | 10 % | 0 |
| ThetaData 2023-2026 | 886 | 54 | 201 | 24 % | 1 |

**It is noise, not a rate that moves.** Consecutive changes are correlated at
−0.44 to −0.50, and the variance of a 20-day change is 5 to 6 % of 20 daily
ones: white noise gives −0.5 and 5 %, a rate that wanders 0 and 100 %. On
average the short end is 30 to 40 bp above the overnight rate, the order of the
box rate's spread over Treasuries (van Binsbergen, Diamond and Grotteria 2022,
accepted version p. 4: 40 bp, 65 bp below three months).

## Causes

| Candidate | What it predicts | What is observed | Verdict |
|---|---|---|---|
| Sensitivity, dr = dDF / (T DF) | An error on DF independent of T | Realised error of the free DF: 4.3 to 4.6 bp from 2 to 45 days (ThetaData); 13 to 7 (OptionsDX 2010-2018), 8 to 5 (2019-2023) | **Main cause** |
| Errors shared by the strikes | Standard error too small; one error for the session | Realised / stated 3.4 to 5.4 (ThetaData), 2.4 to 3.0 (OptionsDX). Two expiries of a session correlated at 0.30 to 0.44 | **Why the bad node is accepted** |
| Near and far strikes quoted at different instants | Both wings off the near strikes' line by the *same* amount | Level 0.6 to 1.3 bp of the index, tilt 0.2 to 0.6. A level of their own for the far strikes cuts the DF error by 16 % (ThetaData), 3 and 22 % (OptionsDX) | **Contributes**, inferred |
| Settlement lag | A coefficient of 1 on r × extra days | 1.00 (0.04) on ThetaData, 1.06 (0.07) on OptionsDX 2019-2023, sessions above 2 %. Nothing readable in 2010-2018: −0.05 (0.59), 70 sessions | **Confirmed**; 13 % of the variance of ThetaData's changes * |
| Another node each day | Smaller moves when the node stays | Median 33, 33, 41 bp with the same expiry, 43, 39, 57 with another (periods as above) * | Secondary |
| A real move of the box rate | Two vendors move together | Errors of the two vendors on one expiry and session: rank correlation 0.12 | Rejected |
| Quarter and year ends | A jump of −ln DF across the date | −0.6 to +0.3 bp of DF * | Rejected |
| T wrong by a day | An error proportional to r | As much noise in 2012-2016, near zero rates, as in 2024 * | Rejected, but for the lag |
| AM / PM settlement | 6.5 hours of r: 0.3 bp of DF at 4.5 % | 4 to 8 bp | Rejected |
| American roots mixed in | A tilt growing with T | Only ^SPX and ^XSP, European, feed the fits | Rejected |
| Strike range, weights | Another choice is quieter | 3 % band: 1.3 to 2.2 times noisier. 20 % band: −16 to +4 %. Equal weights: +4 to +21 % | Rejected |
| Tick rounding | 0.1 bp of DF (synthetic) * | 4 to 8 bp | Rejected |

\* One-off computation of the study, not printed by the script.

**Settlement.** Cboe's specification of SPXO says that exercise "will result in
delivery of cash on the business day following expiration". No text dating the
premium was found: that it is paid the next business day is read from the quotes.
Of seven rules tried, one day each fits best on both sources. * On ThetaData the
short end is 7 bp *below* the overnight rate on Fridays and 39 above on other
days; counted from payment to payment, 17 and 21 above. *

**The fit itself is right**: exact synthetic quotes give the rate back, and an
error shared by the strikes does not show in its standard error
(`tests/unit/test_measure_short_end.py`).

**The literature does not read so short a rate from one snapshot.** Van
Binsbergen, Diamond and Grotteria ("Risk-Free Interest Rates", JFE 143(1),
§2.3, eq. 13) fit every minute and take the median of the day; their standard
error has the same 1 / T and the same assumption of uncorrelated errors. Diamond
and Van Tassel (2021, p. 11) also take daily medians of minute fits, from three
months on. End-of-day chains hold one snapshot.

## What it costs

- **^SPX and ^XSP vols and forwards: almost nothing.** The forward is refitted
  at the curve's DF: it moves by 0.11 bp (95th percentile) and the vols by about
  0.01 point against the best curves below, on sampled chains. *
- **ETFs and stocks: a little.** Their forward is a carry at this rate: 2 bp at
  14 to 30 days (median; 7 at the 95th percentile), or 0.1 and 0.4 vol point near
  the money, of opposite signs for calls and puts. *
- **`implied_rate` under two months is not a rate to read.** quant-modeling and
  quant-backtest read `discount` and `forward`, not this column; the rate that
  quant-modeling's Pricing page derives from `discount` carries the same noise.

## The remedies compared

**Criterion**, committed (ad97290) before any remedy was computed. A curve is
judged on quotes it has not seen: the same expiry's own parity in other sessions
of the vendor, and in the other vendor's chain. (1) Mean squared error, in bp of
DF; (2) no bias, since a curve pulled towards SOFR would look quiet; (3) noise,
to break a tie only; (4) constants chosen on OptionsDX 2010-2018.

**Departures from it.** The sessions are those one week before and after, not
the adjacent ones: same weekday, so neither day count is favoured (adjacent
sessions with the same lag agree *). Each curve's own error was added: the
product of its errors against the two weeks, where the targets' noise drops out.
Noise is given at 14 days only.

**Curves.** *today*: flat below the first node. *anchor*: the last overnight
rate published before the session, at one day, interpolated to today's first node
(the issue's proposal). *strict*: today's rules with a realistic error, twice the
standard error and a floor of 6.5 bp of DF; the first node goes from 45, 33 and
17 days to 161, 120 and 105 (medians *), flat below. *strict + anchor*: both.
*line*: under a year, zero rate = overnight + b + c T, fitted on every expiry
weighted by that error; b is free, so the curve is not pulled towards SOFR.
*paid*: T counted from payment to payment.

Squared error less today's (negative is better; standard error by session in
brackets), targets of 1.5 to 60 days:

| Curve | OptionsDX 2010-2018 | OptionsDX 2019-2023 | ThetaData | Bias, same order |
|---|---|---|---|---|
| today (its squared error) | 130.5 | 97.6 | 86.1 | −1.0, −0.2, +0.4 |
| anchor | −0.3 (0.5) | −0.9 (0.3) | −1.2 (0.2) | −1.8, −0.8, +0.2 |
| strict | −10.3 (0.9) | −0.8 (0.8) | −6.7 (1.1) | −0.7, +0.1, +0.2 |
| strict + anchor | −2.3 (1.1) | −0.9 (0.8) | −6.5 (1.2) | **−3.4, −2.0, −1.2** |
| line | −8.5 (0.7) | −2.6 (0.6) | −6.6 (1.0) | −1.0, +0.1, +0.6 |
| today, paid | +0.8 (0.3) | −0.8 (0.3) | −1.8 (0.4) | −0.9, −0.4, +0.2 |
| anchor, paid | −0.1 (0.5) | −1.7 (0.4) | −2.9 (0.4) | −1.7, −0.9, +0.1 |
| strict, paid | −10.0 (0.9) | −1.4 (0.8) | −9.0 (1.1) | −0.5, +0.2, +0.3 |
| strict + anchor, paid | −3.4 (1.1) | −2.4 (0.8) | −9.8 (1.1) | **−3.2, −1.7, −0.9** |
| **line, paid** | −8.3 (0.7) | −3.2 (0.6) | −8.7 (1.0) | −0.9, +0.2, +0.6 |

Most of the squared error is the targets' own noise. Biases: standard error 0.13
to 0.17. At 14 to 30 days, in bp of rate:

| | today | anchor | strict | strict + anchor | line | line, paid |
|---|---|---|---|---|---|---|
| Own error, OptionsDX 2010-2018 | 56 | 57 | 35 | 63 | 40 | 41 |
| Own error, OptionsDX 2019-2023 | 56 | 53 | 49 | 51 | 46 | 43 |
| Own error, ThetaData | 57 | 52 | 31 | 31 | 31 | **19** |
| Daily change of the 14-day rate (sd), ThetaData | 93 | 73 | 20 | 4 | 27 | 25 |

Against the other vendor's quotes (147 sessions of 2023), *line, paid* does −5.7
(1.1) and −4.3 (1.7).

- **The anchor alone hardly helps**: the noisy node stays at its other end.
- **Anchor and strict node together are quiet but too low**, by 15 to 55 bp of
  rate at three weeks: SOFR is below the box rate. Only against ThetaData's
  quotes of 2023 is the bias within its error.
- **The strict node fails when policy rates move fast**: in 2022 its flat rate is
  a four-month one, and it does 9 (2) worse than today's curve. *
- **The line beats today's curve in the three periods**, though not in 2022 alone
  (+2 (1.4) *). It does not pass the bias test to the letter in 2010-2018 and on
  ThetaData; neither does today's curve.
- **On the daily snapshot nothing is shown**: 15 sessions. The stored rate goes
  from 4.10 to 5.64 %, the line from 3.84 to 4.75 %. * On ThetaData in December
  2026, 14 sessions: 1.98 to 5.37 % stored, 4.56 to 4.75 % for the line. *

## Recommendation

1. **Count the discounting from payment to payment.** Clear in the quotes since
   2019, but not applied here: it changes the documented meaning of
   `implied_rate` (−ln DF / T) and every stored discount (`METHOD_VERSION`), and
   needs a second maturity beside the vols' T, which must not change.
2. **Replace the flat short end by the line, up to the first strict node.** The
   join at that node is not designed or tested: only maturities under 60 days
   were compared. The simpler choice is the strict node alone, weak in 2022.
3. **Do not anchor on SOFR.**
4. Until then, do not read `implied_rate` under two months as a rate.

1 and 2 would move `implied_rate` by 22 to 38 bp under 60 days (medians by
maturity, ThetaData; 81 to 132 at the 95th percentile) and `discount` by 1 to 2
bp (4 to 8) *; the history would have to be recomputed, the ETFs' trees included.

**Limits.** The premium's date rests on the quotes, not on a rule book. No quote
carries its own time here, so the gap between near and far strikes is inferred
from its shape. With it removed, 3.5 to 8 bp of DF have no identified cause. On
six early closes ThetaData has almost no two-sided index quote (#129).

## Reproducing

    python scripts/measure_short_end.py --source optionsdx --until 2018-12-31 --quotes 24
    python scripts/measure_short_end.py --source optionsdx --since 2019-01-01 --quotes 24
    python scripts/measure_short_end.py --source thetadata --quotes 12
    python scripts/measure_short_end.py --source optionsdx --since 2023-06-01 --against thetadata
