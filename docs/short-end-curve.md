# The short end of the SPX parity curve (#111)

23 December 2026. First what was decided and done (method version 8), then the study it
rests on, as it was read to decide: there, "today" is the method up to version 7.

## Decided on 2026-12-23

1. **Counted from payment to payment for ^SPX and ^XSP: yes.** The ETFs and the stocks
   follow: they read the new curve. Decided next, the same day: **their own days are
   counted from payment to payment too**, before the recompute.
2. The first node's rule from 25 to 10 bp: not now.
3. No overnight anchor.

### What version 8 does

**The index.** Premium and exercise are both paid in cash one business day later, so the
curve's nodes and the index expiries' DF count the whole days between those two payments
(`payment_years`, stored as `discount_ttm`; 0, with DF 1, when both fall on one day, as from
Friday 11 to Monday 14 October 2024, so never divide by it unchecked).

**ETFs and stocks**, the same rules for both (`share_payment_years`). A long call and a
short put at K, with the share sold at the session, leave K to pay against the share
delivered on the exercise. So:

- **DF** runs from the premium's payment, the next business day, to that delivery
  (`discount_ttm`);
- **the forward** carries the close from the payment of shares bought at the session to
  that delivery (`carry_ttm`, a new column).

| Shares paid, and delivered on an exercise | DF counts, less the forward |
|---|---|
| T+3, until 1 September 2017 | two business days more |
| T+2, from 5 September 2017 | one more |
| T+1, from 28 May 2024 | the same days |

Each trade and each exercise follows the rule of its own day. Bought on Friday 24 May 2024
(T+2) and exercised on Tuesday 28 May (T+1), the shares are paid and delivered on the same
Wednesday: no day of carry, one of discounting.

**The vols keep their T** everywhere. On every row `discount` is a price's discount factor
and `forward` the price of the share, or the index, for delivery at the expiry's own
payment; `implied_rate` is −ln DF / T, the rate that gives DF back over the vols' T, and not
a zero rate. For an ETF before 28 May 2024, `implied_yield` holds, beside the dividends, the
day or two of interest that DF counts and the forward does not.

**What the sources say.** OCC's Rule 903 delivers a physically settled option so many
business days after the exercise notice is tendered: the third, then the second at the
compliance date of SEC Rule 15c6-1(a) for the shares' own cycle, 5 September 2017
([82 FR 29598](https://www.govinfo.gov/content/pkg/FR-2017-06-29/pdf/2017-13583.pdf)); then
the first, 28 May 2024
([89 FR 5069](https://www.govinfo.gov/content/pkg/FR-2024-01-25/pdf/2024-01385.pdf)). The
premium is paid the next business day (Options Industry Council, below).

**What is derived here, not read**: the two intervals, from the replication; that a trade or
an exercise follows the rule of its own day, the texts giving a date and no transition; that
an option is exercised at its expiry; and T+1 for the premiums of before 2024. An expiry
beyond a change of rule is counted by the new one even at a session that could not know it:
one day.

What is assumed:

- **One day throughout for the index options.** The two or three days of before 28 May
  2024 are the rule for options delivered in shares. For cash-settled ones no text
  read says they changed, and the quotes of 2019-2023 say one day (1.06 (0.07) below).
- **Columbus Day and Veterans Day are not payment days.** The exchange trades, the banks
  are closed, and FINRA says neither is a settlement date
  ([notice of 1 December 2020](https://www.finra.org/rules-guidance/notices/information-notice-120120)).
  That is about securities; the quotes agree for ^SPX: r times the days these holidays add
  has a coefficient of 1.55 (0.36), where 1 is expected and 0 would be a day like another
  (33 to 208 sessions by sample). *
- **Four weekdays without trading are payment days**, for the index and the shares: the
  exchanges closed at short notice, the clearing did not.
  - *5 December 2018 and 9 January 2025*, days of mourning. Nasdaq calls each "a valid
    settlement date", on which the trades of the usual earlier day settle
    ([alert 2018-99](https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2018-99),
    [alert 2025-1](https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2025-1)). SIFMA's
    [matrix](https://www.sifma.org/resources/unscheduled-close-market-matrix/) shows OCC's
    settlement open in 2025. OCC's own memo 55826, seen only in a search extract as its
    site refuses automated reading, calls that day a business day for money settlement. For
    the index options of 2018 the reading is by analogy.
  - *29 and 30 October 2012*, Hurricane Sandy. The clearing agency was open on the 29th, a
    settlement day ([SEC staff](https://www.sec.gov/files/divisions/marketreg/regulation-sho-faq-regarding-hurricane-sandy.htm));
    SIFMA called the 30th "a good settlement day" in its
    [release of the 29th](https://s201.q4cdn.com/767283836/files/doc_news/2012/10/a03fe3b5-859d-421b-96cb-b4aa8166d101.pdf).
    The New York Fed moved its own Treasury settlements from the 30th to the 31st; nothing
    read says that for options.

  The quotes alone did not settle the days of mourning: 0.30 (0.53), by the reviewer. A next
  closure of this kind must be added by hand (`SETTLED_CLOSURES`). *
- Every other day the exchange closes is no payment day. The quotes agree for Good Friday:
  −0.08 (0.12), where −1 would mean that it pays, by the reviewer. *
- ^XSP: 0.96 (0.28) on the 15 sessions stored, so consistent, but known loosely. *

### What moves

58 sessions spread over the samples, computed by both versions from the same quotes;
the ETFs are SPY, QQQ and IWM, strikes within 5.5 % of the money. Median of the
absolute change, 95th percentile in brackets. *

| Expiry | Curve's zero rate, bp | ^SPX DF, bp | ^SPX vol, points | ETF DF, bp | ETF forward, bp | ETF vol, points |
|---|---|---|---|---|---|---|
| **ThetaData 2023-2026** (24 sessions) | | | | | | |
| 7 to 14 days | 22 (76) | 1.2 (4.4) | 0.001 (0.006) | 1.1 (5.1) | 1.1 (5.0) | 0.05 (0.26) |
| 14 to 30 days | 28 (76) | 0.7 (5.6) | 0.001 (0.006) | 1.3 (5.0) | 0.8 (5.8) | 0.01 (0.22) |
| 30 to 60 days | 18 (47) | 0.0 (4.3) | 0.000 (0.005) | 0.3 (4.1) | 0.1 (5.9) | 0.00 (0.18) |
| 60 to 120 days | 9 (18) | 0.1 (0.4) | 0.000 (0.001) | 0.1 (1.4) | 0.2 (5.2) | 0.00 (0.10) |
| 120 days to 1 year | 4 (9) | 0.0 (0.2) | 0.000 (0.000) | 0.2 (1.3) | 0.3 (5.5) | 0.00 (0.05) |
| over 1 year | 1 (3) | 0.0 (4.5) | 0.000 (0.000) | 0.3 (1.3) | 0.4 (4.7) | 0.00 (0.04) |
| **OptionsDX 2019-2023** (20) | | | | | | |
| 14 to 30 days | 4 (47) | 0.7 (3.7) | 0.001 (0.006) | 0.4 (3.1) | 0.4 (2.8) | 0.01 (0.11) |
| 30 to 60 days | 4 (37) | 0.1 (4.8) | 0.000 (0.006) | 0.4 (3.6) | 0.5 (4.2) | 0.02 (0.14) |
| over 1 year | 1 (3) | 0.0 (0.2) | 0.000 (0.000) | 0.3 (0.9) | 0.3 (3.1) | 0.00 (0.02) |
| **OptionsDX 2012-2018** (14) | | | | | | |
| 14 to 30 days | 2 (34) | 0.4 (1.9) | 0.000 (0.002) | 0.7 (2.0) | 0.3 (1.9) | 0.01 (0.11) |
| 30 to 60 days | 2 (9) | 0.0 (2.0) | 0.000 (0.002) | 0.5 (2.4) | 0.4 (2.8) | 0.00 (0.09) |
| over 1 year | 0 (1) | 0.0 (0.0) | 0.000 (0.000) | 0.4 (0.8) | 0.3 (0.9) | 0.00 (0.01) |

Vols within 2 % of the money. ^SPX's parity residuals do not move (their dispersion over
the band is the same to 0.01 in every row), nor does which of its expiries are accepted;
17 of the ETFs' change side, 12 of them accepted now (4,943 expiries in all).

### The ETFs' own prices

The gap between an ETF's own parity forward and the forward we carry, bp of the forward:
its mean absolute change against today's production, standard error in brackets. *Index
only*: the ETFs read the new curve at their own T. *Version 8*: their days counted too.

**On every stored session**, the parity forwards held fixed and the carry alone moved
(standard errors by blocks of 5 sessions): *

| | Sessions | Index only | Version 8 | Version 8 less index only |
|---|---|---|---|---|
| ThetaData, T+1 | 638 | +0.27 (0.04) | 0.00 (0.02) | **−0.27 (0.04)** |
| ThetaData, T+2 | 248 | +1.03 (0.08) | +0.62 (0.06) | **−0.41 (0.07)** |
| OptionsDX, T+2 | 1,559 | +0.02 (0.03) | +0.04 (0.02) | +0.02 (0.02) |
| OptionsDX, T+3 | 1,906 | −0.13 (0.01) | −0.09 (0.01) | **+0.04 (0.01)** |

These figures precede the four payment days above, which move only the few sessions and
expiries that pay on or across them.

The reviewer found the same apart, on ThetaData: +0.47 (0.03) for the index only and +0.15
(0.02) with the ETFs' days; +1.03 and +0.55 at T+2, +0.26 and 0.00 at T+1; no gain at T+3.

A second review measured version 8 less production again, then with each session's own level
removed, bp: *

| | Gap | Session's level removed |
|---|---|---|
| ThetaData, T+1 | −0.01 (0.02) | −0.13 (0.02) |
| ThetaData, T+2 | +0.68 (0.08) | **−0.45 (0.03)** |
| OptionsDX, T+2 | +0.07 (0.04) | −0.13 (0.03) |
| OptionsDX, T+3 | −0.08 (0.02) | −0.05 (0.02) |

So what ThetaData's T+2 sessions lose is a level common to the session, not the count of days,
which fits better in every period.

**On the 58 sessions, everything recomputed**, trees and rejections included (standard
errors by session): *

| | Expiries | Gap before | Index only | Version 8 | Version 8 less index only |
|---|---|---|---|---|---|
| OptionsDX 2012-2018 | 363 | 15.3 | −0.16 (0.06) | −0.04 (0.07) | +0.11 (0.08) |
| OptionsDX 2019-2023 | 707 | 14.6 | −0.01 (0.10) | +0.19 (0.13) | +0.20 (0.14) |
| ThetaData 2023-2026 | 1,101 | 16.1 | +0.71 (0.19) | +0.34 (0.23) | −0.37 (0.21) |

**Scatter of a session's expiries under 60 days about their own line**, bp, on every stored
session. A level or a slope common to the session, such as a dividend or the spot's
asynchrony, is out of it, so this is the measure that sees the days: *

| | Before | Index only | Version 8 | Version 8 less before, mean absolute |
|---|---|---|---|---|
| ThetaData, T+1 | 1.68 | 1.68 | **1.32** | −0.17 (0.01) |
| ThetaData, T+2 | 2.00 | 1.97 | **1.05** | −0.48 (0.02) |
| OptionsDX, T+2 | 1.37 | 1.36 | **1.02** | −0.17 (0.01) |
| OptionsDX, T+3, rates above 0.5 % (179 sessions) | 0.83 | 0.81 | 0.88 | +0.02 (0.02) |

- **Since September 2017 the count is seen in the quotes**: the scatter falls by a fifth
  to a half.
- **On the gap itself, the gain is on ThetaData only**, and version 8 is still above
  production on its T+2 sessions. The old curve gave the ETFs these days by accident,
  having read them off index expiries of the same dates. The gap's 15 bp are mostly
  dividends and the time between the close and the quotes.
- **The T+3 period shows no gain.** Against the index-only count it is 0.04 bp worse, on a
  gap of 19: more than its standard error, and nothing in size. It stays better than
  production, and its scatter does not move significantly. Rates were about 1 % at
  most, so a day of interest was worth 0.3 bp.

**The cycle is in the quotes.** Within a session, coefficient of the ETFs' parity forward on
r times the extra days of each count, where 1 is expected of the right one: *

| | Counted T+1 | Counted T+2 | Counted T+3 |
|---|---|---|---|
| December 2016 to 1 September 2017, rates about 1 % (118 to 179 sessions) | 0.18 (0.04) | 0.17 (0.04) | **1.04 (0.11) to 1.19 (0.12)** |

| Rates above 2 % | Counted T+1 | Counted T+2 | Both together |
|---|---|---|---|
| ThetaData, June 2023 to 27 May 2024 (248 sessions) | 0.81 (0.01) | 0.87 (0.00) | 0.05 (0.01), **0.83 (0.01)** |
| ThetaData, since 28 May 2024 (638) | 0.82 (0.00) | 0.56 (0.01) | **0.81 (0.01)**, 0.01 (0.00) |

The change of cycle falls on the date of the rule. Two things are not explained: 0.8 and not
1 in the recent years (de-Americanizing at our own forward may pull it back), and 2.6 (0.3)
to 4.5 (0.5) for T+3 when rates were at 0.4 and 0.1 %, too low for this measure.

### What a deploy does, and what it does not

- **By itself**: nothing at once. The next daily run of `options-chain-iv` recomputes the
  stored days of its five-day window, index, ETFs and stocks together. Its older days and
  the whole history stay at versions 6 and 7 until someone runs the commands below.
  `options-chain-history-iv` has no schedule.
- **While versions are mixed**, a day of one source is never mixed: its quotes, expiries
  and registry row are replaced in one transaction. A series across days is: by the table
  above, an ETF's forwards step by about 1 bp and its vols by under 0.1 point at the seam
  (medians; 6 bp and 0.3 point at the 95th percentile).
  `method_version` tells the rows apart, 8 against 6 (ETFs, stocks) and 7 (index).
- **quant-modeling pins no version** (read at its `main` of today). Its site reads the
  latest snapshot, so it moves with the first daily run; the version is part of the
  chain's fingerprint, so a valuation recorded before replays as `drifted_inputs`, which is
  true. Its option backtest reads `forward` and `discount` of ^SPX from
  `chain_history_iv_expiries` without looking at the version: during the recompute, a
  backtest over several years mixes both counts and its fingerprint changes. The site's
  rate at a horizon is −ln DF / T, so **it now shows the extra days, on every ticker**, by
  the weekday: at 4.5 %, 30 bp more at a month, 60 at 15 days, and from a Thursday to its
  Friday, three days of interest over one, 13.5 % (0 % from the Friday before Columbus Day to
  the Monday). Asked there: quant-modeling#853. The DF and the forward, hence the price, are
  the ones meant.
- **No reader of quant-modeling mixes the two times** (read at its `main`, not run). It reads
  `ttm`, `forward` and `discount`, takes ln F and ln DF each as stored at `ttm`, and
  derives its flat rate and yield at a horizon from the two, so both come back there. It
  does not divide by `discount_ttm`, nor rebuild F from DF and the dividends. Its snapshot
  starts in September 2026, where the forward and DF count the same days.

### The recompute

Run at version 8 before 28 December: every stored load carried that version that day
(`scripts/diagnose_parity.py --section versions`). Version 10 makes every day due again, once,
and covers version 9 too (both below). After the deploy, from
`~/data-ingest`, and with no merge during it: a deploy does not wait for a manual run. Nothing locks a day, and two runs that write the same one
end in a duplicate key and a rollback: the daily DAG is paused first, and only one of these
commands runs at a time. The server had 12 to 41 GB free on 23 December: look before
starting, and between years.

```bash
# 0. Disk first: 10 GB free at least, or stop here. Then no other writer, then what is to do
#    (the first line counts the (source, day) pairs).
df -h /var/lib/docker
docker compose exec airflow-scheduler airflow dags pause ingest_options_chain_iv   # wait for a run already started
docker compose run --rm --no-deps ingest run options-chain-history-iv --since 2008-01-01 --until 2026-12-31 --dry-run | head -1

# 1. The snapshot, what the site reads: about 1.5 hours, one process.
docker compose run --rm -T --no-deps ingest run options-chain-iv --since 2026-09-01 </dev/null

# 2. The history, latest years first, vacuumed after each: 6 to 7 hours with 12 workers.
#    Without the VACUUM once OPTION_STORE is files: the table is gone (option-parquet.md).
for y in $(seq 2026 -1 2008); do
  docker compose run --rm -T --no-deps -e CHAIN_HISTORY_IV_WORKERS=12 ingest run options-chain-history-iv --since $y-01-01 --until $y-12-31 </dev/null || break
  docker exec data-ingest-postgres sh -c 'psql -U $POSTGRES_USER -d $POSTGRES_DB -c "VACUUM (ANALYZE) options.chain_history_iv"' || break
done

# 3. Nothing left to compute: the dry runs also see the days never computed, which the query
#    below does not. Expected: for the snapshot 2026-11-26, 11-30, 12-01 and 12-02, for the
#    history thetadata 2025-12-24; anything else is still to do.
docker compose run --rm --no-deps ingest run options-chain-iv --since 2026-09-01 --dry-run
docker compose run --rm --no-deps ingest run options-chain-history-iv --since 2008-01-01 --until 2026-12-31 --dry-run

# 4. All three must say 0: rows of an older version, expiries without DF's days, and ETF or
#    stock expiries without the forward's.
docker exec data-ingest-postgres sh -c 'psql -U $POSTGRES_USER -d $POSTGRES_DB -c "
  SELECT (SELECT count(*) FROM options.chain_history_iv_loads WHERE method_version < 10)
       + (SELECT count(*) FROM options.chain_iv_loads WHERE method_version < 10) AS old_loads,
         (SELECT count(*) FROM options.chain_history_iv_expiries WHERE discount IS NOT NULL AND discount_ttm IS NULL)
       + (SELECT count(*) FROM options.chain_iv_expiries WHERE discount IS NOT NULL AND discount_ttm IS NULL) AS no_discount_ttm,
         (SELECT count(*) FROM options.chain_history_iv_expiries WHERE exercise = '\''american'\'' AND discount IS NOT NULL AND carry_ttm IS NULL)
       + (SELECT count(*) FROM options.chain_iv_expiries WHERE exercise = '\''american'\'' AND discount IS NOT NULL AND carry_ttm IS NULL) AS no_carry_ttm"'

# 5. The days the daily run missed, then only the DAG again: not both at once.
docker compose run --rm -T --no-deps ingest run options-chain-iv </dev/null
docker compose exec airflow-scheduler airflow dags unpause ingest_options_chain_iv
```

- **What always remains.** Four snapshot days, whose ^SPX chain was unusable or withheld. And
  2025-12-24 in the history: every ^SPX expiry of that early close is rejected (#129), so
  the ticker is never registered and each run computes that day again. A chain loaded during
  the recompute is listed too: run its year again.
- **To resume**: the same commands. Without `--full`, a run skips what is at version 10.
- **Duration**: the last runs took 4 h 44 for 21,823 ETF days with 12 workers and 1 h 21 for
  4,370 ^SPX days; the vacuums come on top. Extrapolated, not measured on this version; counting
  the ETFs' days adds no tree and no fit. In all, 7.5 to 8.5 hours with the snapshot.
- **Disk**: a run deletes and inserts, and the space is reused once vacuumed. The fullest
  year, 2023, is 9.8 M rows, so about 3.5 GB of growth at 0.33 KB a row with the indexes,
  and 1 to 2 GB of WAL. In a single run it would be 28 GB: more than the disk has.

### What version 9 changes (26 December 2026)

Three fixes, on few sessions. Every row still takes the new version number, the ETFs' too,
since the curve is one: a recompute already made at version 8 is due again as a whole. If it
was, the sessions below are the only ones whose numbers move, and running the two commands
with `--since D --until D` on each is enough; the others then stay labelled 8,
and the first count of step 4 above is not 0.

- **FRED's rates** are those public at the close (#131). Every session on the FRED curve
  can move, by one day of rates. The issue counted 66 in the history since SOFR exists (36
  `github-mirror`, 24 `optionsdx`, 6 `thetadata`) and none in the snapshot. The
  mirror's 2008-2009 sessions, before SOFR, are on FRED too: the Treasury's yields of a day
  come out after its close, so they move as well, and are not in the 66.
- **SPXO** (#130): the snapshot's sessions from 2026-11-27 that hold the root (33 expiry rows
  to 2026-12-22, on the expiries of 2026-12-16, 2027-01-20 and 2027-02-17), every ticker of
  the day, since the curve can gain a node. The history has no SPXO.
- **Impossible strikes** (#124): the sessions with a strike off the listed grid. The issue
  names two, ^SPX on 2023-08-16 and 2024-07-09, both in the history; its rows of the second still
  pass the recommended filter until it is recomputed. The query below does not find these sessions:
  `python scripts/check_strike_grid.py` does, for every ticker (see "Impossible strikes" in
  [`sources.md`](sources.md)). Reload 2024-07-09 first if the vendor's file is now right.

The list for the first two, read only:

```sql
SELECT 'history' AS chain, source, date, 'fred' AS why FROM options.chain_history_iv_loads
WHERE curve_source = 'fred' AND method_version < 9 GROUP BY source, date
UNION ALL
SELECT 'snapshot', NULL, date, 'fred' FROM options.chain_iv_loads
WHERE curve_source = 'fred' AND method_version < 9 GROUP BY date
UNION ALL
SELECT 'snapshot', NULL, date, 'spxo' FROM options.chain_iv_expiries
WHERE root = 'SPXO' AND rejection_reason = 'unknown_root' GROUP BY date
ORDER BY 1, 3, 2;
```

### What version 10 changes (27 December 2026)

Bit 16 of the ETFs' and stocks' quotes and `n_bound_violations` of their expiries (#117,
"American parity bounds" in [`sources.md`](sources.md)). No forward, vol or rejection moves,
and nothing of ^SPX and ^XSP. Every session with an ETF is due, so the short list of version 9
is no longer enough: the recompute above runs again as a whole.

## In short

The rate our ^SPX curve gives for the next few weeks jumps by 39 to 54 bp a day
(median). Most of that is our measurement, not the market.

- **Why.** The rate is a price slope divided by the time left. The slope's error is
  about the same at every maturity, so at two to three weeks it is worth 90 to 160
  bp of rate. The code lets such points in, because the error it computes is 2.4 to
  5.4 times too small.
- **One part is a miscount.** Cash moves a business day after the trade and after
  the expiry, and the curve counts from trade to expiry. On a Monday, for the Friday
  11 days later, two days of interest are missing: 82 bp when rates are at 4.5 %.
- **What it costs today.** Nothing visible on the ^SPX vols; 0.1 vol point on ETFs
  and stocks, 0.4 on the worst 5 % of cases. Do not read `implied_rate` under two
  months as a rate.

## What there was to decide

1. **Count from payment to payment for ^SPX and ^XSP: recommended.** The ETFs read
   their rate off the same curve, so say what they do (decided: they follow):
   - *they follow* (my choice, its effect on their own prices not measured): one
     curve, and their history recomputed, about 5 hours with 12 workers;
   - *they keep today's curve*: no recompute for them, a second curve in the code.
2. **Tighten the rule of the first node, `NODE_MAX_RATE_SE` from 25 to 10 bp: not
   recommended today.** After decision 1 it still gains on average, but it looks
   worse in 2022, when policy rates moved fast, and no stored session is left to
   confirm it. Look again on 3 May 2027 with the rule written below. Taken later,
   it recomputes the ETFs a second time if they follow.
3. **No overnight anchor**, the issue's proposal: it leaves the noisy point in place.

## The evidence for the diagnosis

Rate of the shortest expiry, ^SPX, from one session to the next, in bp. Three points
are rare (under 1 % of the sessions):

| | Sessions | Median change | 95 % | Above 100 bp | Overnight rate, median |
|---|---|---|---|---|---|
| OptionsDX 2010-2018 | 2,238 | 41 | 137 | 12 % | 0 |
| OptionsDX 2019-2023 | 1,227 | 39 | 127 | 10 % | 0 |
| ThetaData 2023-2026 | 886 | 54 | 201 | 24 % | 1 |

Consecutive changes are correlated at −0.44 to −0.50, and the variance of a 20-day
change is 5 to 6 % of 20 daily ones: white noise gives −0.5 and 5 %, a rate that
wanders 0 and 100 %. DF is the discount factor; its errors are in bp of −ln DF.

| Cause | What it predicts | What is observed |
|---|---|---|
| **Sensitivity**, dr = dDF / (T DF): the main one | An error on DF independent of T | 4.3 to 4.6 bp from 2 to 45 days (ThetaData); 13 to 7 (OptionsDX 2010-2018), 8 to 5 (2019-2023). One 0.05 tick between the low and the high strikes is worth 5 to 7 |
| **Errors shared by the strikes**: why the node is accepted | Standard error too small; one error for the session | Realised / stated 3.4 to 5.4 (ThetaData), 2.4 to 3.0 (OptionsDX). Two expiries of a session correlated at 0.30 to 0.44 |
| **Near and far strikes quoted at different instants**: contributes, inferred | Both wings off the near strikes' line by the *same* amount | Level 0.6 to 1.3 bp of the index, tilt 0.2 to 0.6. A level of their own for the far strikes cuts the DF error by 16 % (ThetaData), 3 and 22 % (OptionsDX) |
| **Settlement lag**: confirmed since 2019 | A coefficient of 1 on r × extra days | 1.00 (0.04) on ThetaData, 1.06 (0.07) on OptionsDX 2019-2023, sessions above 2 %; 13 % of the variance of ThetaData's changes * |
| **A real move of the box rate**: present, the smaller part | Two vendors move together | At 14 to 30 days they share 34 bp of rate, 90 % interval [12, 47]: 14 % of ThetaData's error variance, 6 % of OptionsDX's *. Under 14 days, up to 123 bp, zero included *. Only 147 sessions, June to December 2023, quoted 75 minutes apart (16:00 and 17:15) |

\* One-off computation, not printed by the script. Rejected causes: the appendix.

**When the payments are made.** The premium "is finalized the next trading day"
(Options Industry Council, [July 2024](https://www.optionseducation.org/news/understanding-t-1-conversion));
before 2024 only the quotes date it. The exercise "will result in delivery of cash on
the business day following expiration" (Cboe's specification of SPXO); OCC's rulebook says so of cash-settled options according to a
search extract a reviewer saw, its site refusing automated reading. The lag is +2 days from a Monday-to-Thursday session to a Friday expiry (82 bp on the
Monday 11 days before, 60 on the Thursday 15 days before, at 4.5 %), 0 from Friday to
Friday, −2 from Friday to a Monday-to-Thursday expiry. On ThetaData the short end is 7
bp *below* the overnight rate on Fridays and 39 above on other days; counted from
payment to payment, 17 and 21 above. *

**The weak points of decision 1.** Nothing supports it in 2010-2018, when rates were
too low to see it: coefficient −0.05 (0.59), and the count alone does slightly worse.
The tables below count Columbus Day and Veterans Day as business days and an AM expiry 0.27
day short. With version 8's count the *paid* rows move by 0.4 at most (*today, paid*: +0.9
(0.4), −0.9 (0.3), −1.6 (0.5), then −4.7 (0.9) and −2.2 (0.8)). The script now uses that count.

**The ETFs have another rule**, by their delivery in shares: "What version 8 does" above.

**One snapshot a day is little.** Van Binsbergen, Diamond and Grotteria ("Risk-Free
Interest Rates", JFE 143(1), 2022) take the day's median of fits made every minute;
their standard error (§2.6, eq. 13) has the same 1 / T and assumes uncorrelated errors.

## The remedies compared

**Criterion**, committed (ad97290) before any remedy was computed: judged on quotes the
curve has not seen, the same expiry's own parity in other sessions of the vendor and in
the other vendor's chain. (1) Mean squared error, in bp of DF; (2) no bias, since a
curve pulled towards SOFR would look quiet; (3) noise, to break a tie only; (4)
constants chosen on OptionsDX 2010-2018.

**Departures from it.** The sessions are one week before and after, not adjacent: same
weekday, so neither day count is favoured. Errors are cut at 30 bp of DF (same ranking
without *). Own errors were added; noise is at 14 days only, not against the one-month
Treasury. **The 10 bp rule was added after the comparison.**

*today*: flat below the first node. *paid*: T counted from payment to payment. *10 bp*:
today's code with `NODE_MAX_RATE_SE` at 10 bp. *line*: under a year, zero rate =
overnight + b + c T, fitted on every expiry with a realistic error, b free.

Squared error less today's, targets of 1.5 to 60 days (negative is better; standard
error by session in brackets). DX: OptionsDX, TD: ThetaData. The last two columns are
against the other vendor's quotes, June to December 2023. Standard error of the biases:
0.13 to 0.17, then 0.3 and 0.6.

| Curve | DX 2010-18 | DX 2019-23 | TD 2023-26 | DX 2022 alone | Bias, first three | DX curve, TD quotes; bias | TD curve, DX quotes; bias |
|---|---|---|---|---|---|---|---|
| today (its squared error) | 130.5 | 97.6 | 86.1 | 101.0 | −1.0, −0.2, +0.4 | 50.1; +1.3 | 103.9; −1.0 |
| today, paid | +0.8 (0.3) | −0.8 (0.3) | −1.8 (0.4) | −1.3 (0.5) | −0.9, −0.4, +0.2 | −4.6 (0.9); +0.6 | −2.6 (0.7); −1.0 |
| 10 bp, paid | −8.9 (0.9) | −2.7 (0.8) | −7.1 (0.9) | +1.9 (1.7) | −0.8, −0.2, +0.3 | −7.7 (1.3); +0.7 | −4.6 (1.1); −0.8 |
| line, paid | −8.3 (0.7) | −3.2 (0.6) | −8.7 (1.0) | +1.4 (1.3) | −0.9, +0.2, +0.5 | −5.7 (1.1); +1.5 | −4.3 (1.7); +0.1 |
| **10 bp, paid less today, paid** | −9.7 (0.9) | −1.8 (0.7) | −5.3 (0.8) | **+3.3 (1.7)** | | −3.1 (1.0) | −2.0 (1.0) |

The curve's own error at 14 to 30 days, bp of rate, without the targets' noise (90 %
interval, blocks of 21 sessions), and the sd of its 14-day rate's daily change:

| Curve | DX 2010-18 | DX 2019-23 | TD 2023-26 | Daily change |
|---|---|---|---|---|
| today | 56 [39, 69] | 56 [46, 65] | 57 [45, 67] | 72, 63, 93 |
| today, paid | 60 [44, 73] | 52 [41, 62] | 52 [39, 62] | 73, 60, 85 |
| 10 bp, paid | 38 [−10, 56] | 42 [28, 51] | 30 [−6, 44] | 36, 31, 42 |
| line, paid | 41 [15, 56] | 43 [30, 52] | 19 [−24, 36] | 49, 29, 25 |

- **The last row of the first table is decision 2**, once decision 1 is taken. It gains
  everywhere but in 2022, where it looks worse at about two standard errors (1.4 by
  blocks of 21 sessions).
- **Smoothing may also remove real moves**, since the vendors do share some.
- **It is more than one constant.** The first node goes from 46, 33 and 18 days to 84,
  67 and 26 (medians *), and 140 of 4,351 sessions are left without a parity curve *:
  they need today's rule, or they fall back on FRED.
- **The line's gain is mostly smoothing.** It beats the 10 bp rule on ThetaData alone, by 1.6
  (0.5), and is new code whose join with the longer nodes is not designed.
- **No curve passes the bias test everywhere**, today's included: in 2010-2018 all are
  0.5 to 3.4 bp of DF too low, and the line is 0.5 (0.2) too high on ThetaData.
- **The others**, printed by the script. The anchor alone gains 0.3 to 1.2; with a
  stricter node it reads 0.9 to 3.4 too low, except on ThetaData's quotes of 2023
  (−0.2). Anything flat from a node beyond three months, or one mean rate, loses 7 to 9
  to today's curve in 2022.

**The rule that would change decision 2.** Every stored ^SPX session with a parity curve
was used here, so only new ones can confirm it. On 3 May 2027, on ThetaData's sessions
from 21 December 2026 to 30 April 2027 (90 at most; 60 to 80 give two standard errors if
the gain is the same), *10 bp, paid* passes if its squared error less that of *today,
paid* is under −2 standard errors by session, and its bias within 2 of zero. A pass in a
calm period does not answer 2022: if the overnight rate has moved by less than one point,
say so and decide with that known.

## What today's noise costs

- **^SPX and ^XSP vols and forwards: almost nothing.** The forward is refitted at the
  curve's DF: 0.11 bp (95th percentile) and about 0.01 vol point from the quieter curves. *
- **ETFs and stocks: a little.** Their forward is a carry at this rate. Today's curve is 2
  bp of forward from the line at 14 to 30 days (median; 7 at the 95th percentile), or 0.1
  and 0.4 vol point near the money, of opposite signs for calls and puts. *
- They reach quant-modeling's ETF and stock surfaces and the short rate of its Pricing
  page, and the marks and deltas of quant-backtest's options.

## What the change was expected to cost

- **Numbers that move with decision 1**, under 60 days on ThetaData: `implied_rate` by 16
  to 22 bp (medians by maturity; 42 to 83 at the 95th percentile), `discount` by 0 to 1 bp
  (3 to 5); the ETFs' vols near the money, if they follow, by under 0.1 point (0.2 to 0.5). *
- **Code**: a second maturity beside the vols' T, which must not change, and another
  meaning for `implied_rate` (−ln DF / T).
- **Versions.** If the ETFs follow, `AMERICAN_METHOD_VERSION` goes up with
  `METHOD_VERSION`. Raising the second alone recomputes ^SPX only, and the ETFs' next days
  would then use the new curve under the old version number: two curves, one label.
- **Recompute**, from the last runs in `chain_history_iv_loads`: 21,823 ETF days in 4 h 44
  with 12 workers on 21 December (57 hours on one at most), 4,370 ^SPX days in 1 h 21 on 22
  December. About 1.5 hours for the snapshot ([`sources.md`](sources.md)).

## Appendix: causes rejected

| Candidate | What it predicts | What is observed |
|---|---|---|
| Another node each day | Smaller moves when the node stays | Secondary: median 33, 33, 41 bp with the same expiry, 43, 39, 57 with another * |
| Quarter and year ends | A jump of −ln DF across the date | −0.6 to +0.3 bp of DF * |
| T wrong by a day | An error proportional to r | As much noise in 2012-2016, near zero rates, as in 2024 * |
| AM / PM settlement | 6.5 hours of r: 0.3 bp of DF at 4.5 % | 4 to 8 bp |
| American roots mixed in | A tilt growing with T | Only ^SPX and ^XSP, European, feed the fits |
| Strike range, weights | Another choice is quieter | 3 % band: 1.3 to 2.2 times noisier. 20 % band: −16 to +4 %. Equal weights: +4 to +21 % |
| Tick rounding | 0.1 bp of DF (synthetic) * | 4 to 8 bp |

No quote carries its own time, so the gap between near and far strikes is inferred from
its shape; beyond it, 3.5 to 8 bp of DF are unexplained. Six early closes: see #129.

`python scripts/measure_short_end.py` prints the figures, with:

    --source optionsdx --until 2018-12-31 --quotes 24
    --source optionsdx --since 2019-01-01 --quotes 24
    --source optionsdx --since 2022-01-01 --until 2022-12-31
    --source thetadata --quotes 12
    --source optionsdx --since 2023-06-01 --against thetadata
    --source thetadata --until 2023-12-31 --against optionsdx
    --source thetadata --since 2026-12-21 --until 2027-04-30    # in May 2027
