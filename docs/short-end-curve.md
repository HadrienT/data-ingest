# The short end of the SPX parity curve (#111)

Work in progress. This first version holds only the criterion by which the
remedies are compared, written on 2026-12-23 before any of them was computed.

## Criterion, fixed before the comparison

What is known at this point: the free discount factors of one session share an
error (two expiries of one session are correlated at 0.3 to 0.4), while the
errors of two vendors on the same contract and session are not (0.0 to 0.1),
nor are those of consecutive sessions. A remedy must therefore not be judged on
the other expiries of its own snapshot: it would be rewarded for following the
snapshot's error.

1. **Main criterion: repricing parity on quotes the curve has not seen.** The
   target is the free parity discount factor of the same expiry (1.5 to 60
   days) (a) by the other vendor in the same session, where both exist, and
   (b) in the previous and the next session of the same vendor, moved by the
   overnight rate over the day between. The target's own noise is the same for
   every remedy, so the remedies are ranked by the mean squared error in basis
   points of DF, its difference from today's method, and the standard error of
   that difference by session.
2. **Bias.** The mean error against the same targets must be zero within its
   standard error. A curve pulled towards SOFR would look quiet and fail here,
   if the box rate is above SOFR at the short end.
3. **Noise.** The day-to-day change of the rate at 7, 14 and 30 days, against
   that of the overnight rate and of the one-month Treasury yield. It breaks a
   tie only: a constant has no noise.
4. Constants are chosen on OptionsDX 2010-2018 and the figures reported on
   OptionsDX 2019-2023 and ThetaData 2023-2026.

Remedies: flat below the first node, as today; an overnight anchor (the last
rate published before the session) interpolated to today's first node; a first
node accepted on a realistic standard error in rate, flat below or with the
anchor; a smooth curve weighted by those errors; each with and without the
settlement lag of the cash flows, if that lag is confirmed.
