"""Why the short end of the ^SPX parity curve moves from day to day (#111).

The figures of docs/short-end-curve.md, from the stored expiries of
`options.chain_history_iv_expiries`, FRED's overnight rates and, for the last
section, a sample of the stored chains. Reads only; prints aggregates only
(rates, basis points, counts), no quote.

1. `size`: the day-to-day change of the rate below the first node.
2. `settlement`: is the discounting counted between the cash flows (premium
   and exercise paid one business day later) or between the trade and the
   expiry?
3. `precision`: the free discount factors' realised errors against their
   standard errors.
4. `remedies`: curves compared on parity quotes they have not seen, those of
   the weeks before and after, or another vendor's (`--against`).
5. `quotes`: where in the strikes the error comes from, one session in N.

    python scripts/measure_short_end.py --source thetadata          # PG* variables
    python scripts/measure_short_end.py --source optionsdx --since 2019-01-01 --quotes 36

"today" is the count from trade to expiry, the method up to version 7, and
"today, paid" the one decided on 2026-12-23 (version 8), whatever the version
of the rows read.

Units: `y` is -ln DF in basis points, the unit in which the error does not
depend on the maturity; a rate is y / T.
"""

from __future__ import annotations

import argparse
from datetime import date
from typing import Callable, Dict, Optional, Tuple

import numpy as np
import pandas as pd

from data_ingest.options import option_store, parity, rates
from data_ingest.sources import options_chain_iv as iv

SOURCES = ("optionsdx", "thetadata")
#: Runs a query, returns its rows. The script's own opens a read-only session.
Reader = Callable[[str], pd.DataFrame]

#: The error of a free discount factor its standard error does not see, in bp
#: of DF: about what OptionsDX's 14 to 30 day expiries of 2010-2018 show.
FLOOR_BP = 6.5
#: Realised errors of the mids are not independent across strikes: the stated
#: standard error is doubled before the floor is added.
SE_FACTOR = 2.0
#: Expiries the line is fitted on, in years.
LINE_MAX_TTM = 1.0
FITS = ("today", "own level", "3 % band", "20 % band", "equal weights")
CURVES = ("today", "anchor", "strict", "strict+anchor", "line", "10 bp", "90 days", "mean")
#: "10 bp" and "90 days": today's code with NODE_MAX_RATE_SE or NODE_MIN_TTM
#: changed to this. "mean": one zero rate, the weighted mean of those under
#: MEAN_MAX_TTM years. Added after the comparison, to see what the line adds to
#: a plain smoothing.
OTHER_MAX_RATE_SE, OTHER_MIN_TTM, MEAN_MAX_TTM = 0.0010, 90.0 / 365.0, 0.5
#: The first method version whose stored curve counts from payment to payment.
PAID_VERSION = 8
#: Sessions the bootstrap of `own_error` draws together, and its draws.
BLOCK, DRAWS = 21, 2000


# ---------------------------------------------------------------- settlement


def settlement_days(sessions: pd.Series, expiries: pd.Series, holidays: np.ndarray, premium: int = 1,
                    exercise: int = 1) -> np.ndarray:
    """Calendar days by which the interval between the two cash flows (the
    premium `premium` business days after the trade, the exercise `exercise`
    business days after the expiry) exceeds that between trade and expiry. With
    one day each, a Friday expiry bought on a Monday to Thursday is financed
    for two days more than its calendar maturity, on a Friday for none."""
    def paid(days: pd.Series, lag: int) -> np.ndarray:
        return np.busday_offset(pd.DatetimeIndex(days).values.astype("datetime64[D]"), lag, roll="backward",
                                holidays=holidays)
    calendar = (pd.DatetimeIndex(expiries) - pd.DatetimeIndex(sessions)).days
    return (paid(expiries, exercise) - paid(sessions, premium)).astype(int) - np.asarray(calendar)


# -------------------------------------------------------------------- inputs


def overnight(fred: pd.DataFrame, sessions: pd.Series) -> np.ndarray:
    """The last overnight rate dated before each session (published that
    morning), continuously compounded: SOFR, the fed funds rate before it."""
    wide = {k: g.set_index("date")["value"].sort_index() for k, g in fred.dropna().groupby("series_id")}
    sofr = wide.get("SOFR", pd.Series(dtype=float))
    effr = wide.get("EFFR", pd.Series(dtype=float))
    if len(sofr) and len(effr):
        effr = effr[effr.index < sofr.index[0]]
    series = pd.concat([s for s in (effr, sofr) if len(s)])
    at = pd.DatetimeIndex(series.index).searchsorted(pd.DatetimeIndex(sessions), side="left") - 1
    return np.log1p(series.to_numpy()[at] / 36000.0) * 365.0


def prepare(expiries: pd.DataFrame, fred: pd.DataFrame) -> pd.DataFrame:
    """One row per expiry whose own parity gives a discount factor."""
    e = expiries[(expiries["free_discount"] > 0) & (expiries["free_discount_se"] > 0) & (expiries["ttm"] > 0)
                 & expiries["root"].isin(list(iv.SETTLEMENT)) & (expiries["discount_source"] == "parity")].copy()
    for column in ("date", "expiry"):
        e[column] = pd.to_datetime(e[column])
    e["days"] = e["ttm"] * 365.0
    e["extra"] = settlement_days(e["date"], e["expiry"], iv._PAYMENTS.holidays)
    # Whole days, as `iv.payment_years` counts them.
    e["paid_ttm"] = ((e["expiry"] - e["date"]).dt.days + e["extra"]) / 365.0
    e["overnight"] = overnight(fred, e["date"])
    e["y"] = -np.log(e["free_discount"]) * 1e4
    e["se"] = e["free_discount_se"] / e["free_discount"] * 1e4
    # The stored curve: its day count, so the curve it is, depends on the version.
    e["stored"], e["stored_paid"] = -np.log(e["discount"]) * 1e4, e["method_version"] >= PAID_VERSION
    e["stored_rate"] = e["stored"] / 1e4 / e["paid_ttm"].where(e["stored_paid"], e["ttm"])
    e["ratio"] = e["parity_dispersion"] / e["parity_half_band"].clip(lower=1e-12)
    e["usable"] = (e["parity_half_band"] / (e["discount"] * e["forward"]) <= iv.MAX_RELATIVE_HALF_BAND) & (
        e["ratio"] <= rates.NODE_MAX_DISPERSION)
    return e[(e["paid_ttm"] > 0)].sort_values(["date", "ttm"]).reset_index(drop=True)


# -------------------------------------------------------------------- curves


def strict_nodes(ttm: np.ndarray, y: np.ndarray, se: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Today's node rules with a standard error that has a floor."""
    rate, rate_se = y / 1e4 / ttm, np.hypot(FLOOR_BP, SE_FACTOR * se) / 1e4 / ttm
    keep = rate_se <= rates.NODE_MAX_RATE_SE
    ttm, rate, rate_se = ttm[keep], rate[keep], rate_se[keep]
    if len(ttm) > 2:
        near = rates._clean_nodes(ttm, rate)
        ttm, rate, rate_se = ttm[near], rate[near], rate_se[near]
    return rates._merge_close(ttm, rate, rate_se) if len(ttm) else (ttm, rate)


def line(ttm: np.ndarray, y: np.ndarray, se: np.ndarray, base: float) -> Optional[Tuple[float, float]]:
    """(b, c) of the zero rate base + b + c T fitted on the discount factors
    under a year, each weighted by its realistic error, Huber's loss. `base`,
    the overnight rate, only sets where b is counted from: the fit is free to
    be above or below it."""
    near = ttm < LINE_MAX_TTM
    if near.sum() < rates.MIN_NODES:
        return None
    t = ttm[near]
    target, scale = y[near] / 1e4 - base * t, np.hypot(FLOOR_BP, SE_FACTOR * se[near]) / 1e4
    design = np.column_stack([t, t * t]) / scale[:, None]
    robust = np.ones(len(t))
    coefficients = np.zeros(2)
    for _ in range(15):
        root = np.sqrt(robust)
        coefficients, *_ = np.linalg.lstsq(design * root[:, None], target / scale * root, rcond=None)
        distance = np.abs(target / scale - design @ coefficients)
        robust = np.minimum(1.0, parity.HUBER_K / np.maximum(distance, 1e-12))
    return float(coefficients[0]), float(coefficients[1])


def curves(day: pd.DataFrame, ttm: str) -> Optional[Dict[str, np.ndarray]]:
    """-ln DF (bp) of every curve at each expiry of one session, with the
    maturities of column `ttm`: `ttm` (trade to expiry) or `paid_ttm` (premium
    to exercise payment). None when the session has too few nodes for the first
    five; NaN for one of the last three that has none."""
    n = day[day["usable"]]
    if len(n) < rates.MIN_NODES:
        return None
    t, y, se, at = n[ttm].to_numpy(), n["y"].to_numpy(), n["se"].to_numpy(), day[ttm].to_numpy()
    base = float(day["overnight"].iloc[0])

    def nodes_of(keep: np.ndarray) -> Optional[rates.DiscountCurve]:
        df = np.exp(-y[keep] / 1e4)
        return rates.from_parity(list(zip(t[keep], df, se[keep] / 1e4 * df, n["ratio"].to_numpy()[keep])), None)
    flat = nodes_of(np.ones(len(t), dtype=bool))
    strict_t, strict_r = strict_nodes(t, y, se)
    fitted = line(t, y, se, base)
    if flat is None or fitted is None or not len(strict_t):
        return None

    def anchored(nodes: np.ndarray, zero: np.ndarray) -> np.ndarray:
        return np.interp(at, np.r_[1.0 / 365.0, nodes], np.r_[base, zero])
    zero_rates = {
        "today": flat.rate(at),
        "anchor": anchored(flat.ttm, flat.zero_rate),
        "strict": np.interp(at, strict_t, strict_r),
        "strict+anchor": anchored(strict_t, strict_r),
        "line": base + fitted[0] + fitted[1] * at,
    }
    # Filtering first is what the changed constant does: both are tighter than today's.
    for name, keep in (("10 bp", se / 1e4 / t <= OTHER_MAX_RATE_SE), ("90 days", t >= OTHER_MIN_TTM)):
        found = nodes_of(keep)
        zero_rates[name] = np.full(len(at), np.nan) if found is None else found.rate(at)
    short = t < MEAN_MAX_TTM
    weight = (t[short] / np.hypot(FLOOR_BP, SE_FACTOR * se[short])) ** 2
    zero_rates["mean"] = np.full(len(at), np.average(y[short] / 1e4 / t[short], weights=weight) if short.any() else np.nan)
    return {name: zero * at * 1e4 for name, zero in zero_rates.items()}


def with_curves(e: pd.DataFrame) -> pd.DataFrame:
    """`e` up to 60 days, with every curve's value under both day counts
    (`<name>` and `<name>, paid`)."""
    out = []
    for _, day in e.groupby("date"):
        calendar, paid = curves(day, "ttm"), curves(day, "paid_ttm")
        if calendar is None or paid is None:
            continue
        columns = {**calendar, **{f"{k}, paid": v for k, v in paid.items()}}
        # The stored curve itself, not its reconstruction from the refit's
        # dispersions (equal on 99 % of the sessions).
        columns["today, paid" if day["stored_paid"].iloc[0] else "today"] = day["stored"].to_numpy()
        out.append(day.assign(**columns)[(day["days"] > 1.5) & (day["days"] < 60)])
    return pd.concat(out, ignore_index=True)


# ------------------------------------------------------------------- figures


def robust_sd(x: pd.Series) -> float:
    return float(1.4826 * np.nanmedian(np.abs(x - np.nanmedian(x))))


def clustered_mean(x: pd.Series, clusters: pd.Series) -> Tuple[float, float]:
    """Mean and its standard error, the observations of a cluster dependent;
    the missing ones are left out."""
    x, clusters = x[x.notna()], clusters[x.notna()]
    mean = float(x.mean())
    sums = (x - mean).groupby(clusters.to_numpy()).sum()
    return mean, float(np.sqrt((sums ** 2).sum()) / len(x))


def size(e: pd.DataFrame) -> Dict[str, float]:
    """The rate below the first node, session after session, in bp."""
    short = e.groupby("date").first()
    rate, base = short["stored_rate"] * 1e4, short["overnight"] * 1e4
    change = rate.diff().dropna()
    gap = rate - base
    return {
        "sessions": len(short), "median |change|": change.abs().median(), "p95 |change|": change.abs().quantile(0.95),
        "max |change|": change.abs().max(), "share above 100 bp (%)": 100.0 * (change.abs() > 100).mean(),
        "autocorrelation of the changes": change.autocorr(1),
        "variance of 20-day changes over 20 x daily": gap.diff(20).var() / (20.0 * gap.diff().var()),
        "gap to overnight, mean": gap.mean(), "gap, sd": gap.std(),
        "overnight rate, median |change|": base.diff().abs().median(),
    }


def settlement(e: pd.DataFrame, min_rate: float = 0.02) -> Dict[str, float]:
    """Regression of y on the overnight rate times the extra days, with a free
    spread over T and an intercept: 1 if the discounting runs from payment to
    payment (1 + s / r with a box rate s above the overnight rate r), 0 if from
    trade to expiry. Standard error clustered by session."""
    d = e[(e["days"] > 1.5) & (e["days"] < 60) & (e["overnight"] > min_rate)]
    x = np.column_stack([d["overnight"] * d["extra"] / 365.0 * 1e4, d["ttm"] * 1e2, np.ones(len(d))])
    y = (d["y"] - d["overnight"] * d["ttm"] * 1e4).to_numpy()
    w = 1.0 / np.maximum(d["se"].to_numpy(), 3.0) ** 2
    robust = np.ones(len(d))
    for _ in range(20):
        ww = w * robust
        bread = np.linalg.inv((x * ww[:, None]).T @ x)
        beta = bread @ (x * ww[:, None]).T @ y
        z = np.abs(y - x @ beta) * np.sqrt(w)
        robust = np.minimum(1.0, parity.HUBER_K * 1.4826 * np.median(z) / np.maximum(z, 1e-12))
    scores = pd.DataFrame(x * (ww * (y - x @ beta))[:, None]).groupby(d["date"].to_numpy()).sum().to_numpy()
    covariance = bread @ (scores.T @ scores) @ bread
    return {"expiries": len(d), "sessions": d["date"].nunique(), "coefficient": float(beta[0]),
            "standard error": float(np.sqrt(covariance[0, 0]))}


def realised_errors(e: pd.DataFrame) -> pd.DataFrame:
    """`error`: y less the overnight rate and the spread of the 60 to 120 day
    expiries over it (their median, then a median over 21 sessions), from
    payment to payment."""
    e = e.assign(spread=e["y"] / 1e4 / e["paid_ttm"] - e["overnight"])
    spread = e[(e["days"] > 60) & (e["days"] < 120)].groupby("date")["spread"].median()
    spread = spread.rolling(21, center=True, min_periods=5).median()
    e["error"] = e["y"] - (e["overnight"] + e["date"].map(spread)) * e["paid_ttm"] * 1e4
    return e[(e["days"] > 1.5) & (e["days"] < 60)].dropna(subset=["error"])


def precision(errors: pd.DataFrame) -> pd.DataFrame:
    bucket = pd.cut(errors["days"], [1.5, 7, 14, 21, 30, 45, 60])
    g = errors.groupby(bucket, observed=True)
    return pd.DataFrame({
        "expiries": g.size(), "stated se (bp of DF)": g["se"].median(), "realised sd (bp of DF)": g["error"].agg(robust_sd),
        "realised / stated": g[["error", "se"]].apply(lambda x: robust_sd(x["error"] / x["se"])),
        "as a rate (bp)": g[["error", "paid_ttm"]].apply(lambda x: robust_sd(x["error"] / x["paid_ttm"])),
    })


def shared_in_session(errors: pd.DataFrame, bound: float = 40.0) -> float:
    """Correlation of the errors of two expiries of one session."""
    x = errors["error"].clip(-bound, bound)
    x = x - x.mean()
    g = x.groupby(errors["date"].to_numpy())
    total, squares, n = g.sum(), (x ** 2).groupby(errors["date"].to_numpy()).sum(), g.size()
    return float((total ** 2 - squares).sum() / (n * (n - 1)).sum() / (x ** 2).mean())


KEY = ["date", "expiry", "root"]


def neighbours(c: pd.DataFrame, shift_days: int = 7) -> pd.DataFrame:
    """`target`: the same expiry's own parity one week before and one after,
    brought to the session by the overnight rate. Same weekday, so both day
    counts agree on the days in between."""
    out = []
    for shift in (-shift_days, shift_days):
        other = c[KEY + ["y", "overnight", "paid_ttm", "extra"]].copy()
        other["date"] = other["date"] - pd.Timedelta(days=shift)
        m = c.merge(other, on=KEY, suffixes=("", "_other"))
        m = m[m["extra"] == m["extra_other"]]
        out.append(m.assign(shift=shift, target=m["y_other"] + 1e4 * (
            m["overnight"] * m["paid_ttm"] - m["overnight_other"] * m["paid_ttm_other"])))
    return pd.concat(out, ignore_index=True)


def same_session(c: pd.DataFrame, other: pd.DataFrame) -> pd.DataFrame:
    """`target`: the same expiry's own parity in another vendor's chain of the
    same session."""
    return c.merge(other[KEY + ["y"]].rename(columns={"y": "target"}), on=KEY)


NAMES = [n + s for s in ("", ", paid") for n in CURVES]


def remedies(c: pd.DataFrame, bound: float = 30.0) -> pd.DataFrame:
    """Each curve's mean squared error against `target` less today's, less that
    of today's and of the line counted from payment to payment, and its mean
    error, with standard errors by session (bp of DF, errors cut at `bound`). The target's
    own noise is in every line alike. `covered`: the share of the targets for
    which the curve exists, in %; the rest of its line is about them."""
    error = {n: (c[n] - c["target"]).clip(-bound, bound) for n in NAMES}
    rows = []
    for n in NAMES:
        gain, gain_se = clustered_mean(error[n] ** 2 - error["today"] ** 2, c["date"])
        paid, paid_se = clustered_mean(error[n] ** 2 - error["today, paid"] ** 2, c["date"])
        more, more_se = clustered_mean(error[n] ** 2 - error["line, paid"] ** 2, c["date"])
        bias, bias_se = clustered_mean(error[n], c["date"])
        rows.append({"curve": n, "squared error": (error[n] ** 2).mean(), "less today's": gain, "(se)": gain_se,
                     "less today, paid's": paid, "  (se)": paid_se, "less line, paid's": more, " (se)": more_se, "bias": bias, "(se) ": bias_se,
                     "covered": 100.0 * error[n].notna().mean()})
    return pd.DataFrame(rows).set_index("curve")


def own_error(target: pd.DataFrame, bound: float = 30.0) -> pd.DataFrame:
    """Root mean square error of each curve itself, bp of rate: the mean product
    of its errors against the week before and the week after, whose own errors
    are independent and drop out. Signed: negative when only noise is left. With
    its 90 % interval, a bootstrap by blocks of BLOCK sessions."""
    keys = KEY + ["days"]
    before, after = (target[target["shift"] == s].set_index(keys) for s in sorted(target["shift"].unique()))
    both = before.join(after[["target"]].rename(columns={"target": "target_after"}), how="inner")
    product = pd.DataFrame({n: (both[n] - both["target"]).clip(-bound, bound)
                            * (both[n] - both["target_after"]).clip(-bound, bound) / both["paid_ttm"] ** 2 for n in NAMES})
    session = product.index.get_level_values("date")
    block = pd.Series(np.arange(session.nunique()) // BLOCK, index=np.sort(session.unique())).reindex(session).to_numpy()
    sums, counts = product.groupby(block).sum().to_numpy(), product.notna().groupby(block).sum().to_numpy()
    drawn = np.random.default_rng(0).integers(0, len(sums), (DRAWS, len(sums)))
    low, high = np.quantile(sums[drawn].sum(axis=1) / counts[drawn].sum(axis=1), (0.05, 0.95), axis=0)
    root = {"own error": product.mean().to_numpy(), "5 %": low, "95 %": high}
    return pd.DataFrame({k: np.sign(v) * np.sqrt(np.abs(v)) for k, v in root.items()}, index=NAMES)


def noise(c: pd.DataFrame, days: float = 14.0) -> pd.Series:
    """Standard deviation of the day-to-day change of each curve's rate at the
    expiry nearest `days`, in bp."""
    near = c.assign(distance=(c["days"] - days).abs()).sort_values("distance").groupby("date").first().sort_index()
    near = near[near["distance"] < 4]
    return pd.Series({n + s: (near[n + s] / near[t]).diff().std()
                      for s, t in (("", "ttm"), (", paid", "paid_ttm")) for n in CURVES})


# -------------------------------------------------------------------- quotes


def wings(chain: pd.DataFrame, discount: float) -> Optional[Dict[str, float]]:
    """How far the far strikes' C - P is from a line of slope -`discount`
    through the near ones, in bp of the index: `level`, what the two wings (3
    to 7.5 % below the money, 2 to 5 % above) share, `tilt`, half of what sets
    them apart; and the error of the free fit's discount (bp of DF), today's and
    with a level of its own for the strikes beyond 2 %, other bands and other
    weights. An index that moved between the quotes of the near strikes and those
    of the far ones is a level; in-the-money mids all too high, or a wrong
    discount, are a tilt."""
    both = parity.pairs(chain)
    if len(both) < 20:
        return None
    forward = parity.first_forward(both)
    strike, value = both.index.to_numpy(dtype=float), parity._mid_diff(both)
    k = np.log(strike / forward)
    spread = np.hypot(both["ask_c"] - both["bid_c"], both["ask_p"] - both["bid_p"]).to_numpy()
    residual = value + discount * strike
    low, high, near = (k > -0.075) & (k < -0.03), (k > 0.02) & (k < 0.05), np.abs(k) < 0.01
    if min(low.sum(), high.sum(), near.sum()) < 3:
        return None
    left, right = ((np.median(residual[side]) - np.median(residual[near])) / forward * 1e4 for side in (low, high))
    weights = 1.0 / np.maximum(spread ** 2, 0.01 ** 2)
    band = np.abs(k) <= parity.PARITY_BAND
    level, slope, far = np.ones(len(k)), strike - forward, (np.abs(k) > 0.02).astype(float)
    fits = {
        "today": (band, weights, (level, slope)),
        "own level": (band, weights, (level, slope, far)),
        "3 % band": (np.abs(k) <= 0.03, weights, (level, slope)),
        "20 % band": (np.abs(k) <= 0.20, weights, (level, slope)),
        "equal weights": (band, np.ones(len(k)), (level, slope)),
    }
    out = {"level": (left + right) / 2.0, "tilt": (right - left) / 2.0,
           "strike sd": float(np.sqrt(np.cov(strike[band], aweights=weights[band])))}
    for name, (used, weight, columns) in fits.items():
        fitted, _, _ = parity._huber(np.column_stack(columns)[used], value[used], weight[used])
        out[name] = -np.log(max(-fitted[1], 1e-9) / discount) * 1e4
    return out


def chain_of(read: Reader, source: str, day: date, first: date, last: date) -> pd.DataFrame:
    """The ^SPX quotes of a session, for the expiries from `first` to `last`."""
    columns = ["expiry", "root", "option_type", "strike", "bid", "ask"]
    if not option_store.store().reads_files:
        return read(f"SELECT {', '.join(columns)} FROM options.chain_history "
                    f"WHERE source = '{source}' AND date = '{day}' AND ticker = '^SPX' "
                    f"AND expiry BETWEEN '{first}' AND '{last}'")
    import psycopg

    from data_ingest.config import dsn

    with psycopg.connect(dsn(), options="-c default_transaction_read_only=on") as conn:
        chain = option_store.rows(conn, "chain_history", source, "^SPX", day, day, columns)
    return chain[chain["expiry"].between(first, last)].reset_index(drop=True)


def quotes(read: Reader, source: str, errors: pd.DataFrame, every: int) -> pd.DataFrame:
    """`wings` of the 7 to 60 day expiries of one session in `every`, against
    the discount `realised_errors` expects."""
    reference = errors[(errors["days"] > 7) & (errors["days"] < 60)]
    rows = []
    for day in sorted(reference["date"].unique())[::every]:
        expected = reference[reference["date"] == day].set_index(["root", "expiry"])
        near = expected.index.get_level_values("expiry")
        chain = chain_of(read, source, pd.Timestamp(day).date(), near.min().date(), near.max().date())
        chain["expiry"] = pd.to_datetime(chain["expiry"])
        for key, group in chain.groupby(["root", "expiry"]):
            if key in expected.index:
                found = wings(group, float(np.exp(-(expected.at[key, "y"] - expected.at[key, "error"]) / 1e4)))
                if found is not None:
                    rows.append({"date": day, **found})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------- main


def inputs(read: Reader, source: str, since: str, until: str) -> pd.DataFrame:
    columns = ("date, expiry, root, ttm, forward, discount, discount_source, free_discount, "
               "free_discount_se, parity_dispersion, parity_half_band, method_version")
    expiries = read(f"SELECT {columns} FROM options.chain_history_iv_expiries "
                    f"WHERE source = '{source}' AND ticker = '^SPX' AND n_pairs IS NOT NULL "
                    f"AND date BETWEEN '{since}' AND '{until}'")
    fred = read("SELECT series_id, date, value FROM macro.fred_series_latest "
                "WHERE series_id IN ('SOFR', 'EFFR') AND date >= '2009-12-01'")
    fred["date"] = pd.to_datetime(fred["date"])
    return prepare(expiries, fred)


def database(query: str) -> pd.DataFrame:
    import psycopg

    from data_ingest.config import dsn

    with psycopg.connect(dsn(), options="-c default_transaction_read_only=on") as conn:
        return iv._read(conn, query, None)


def report(read: Reader, source: str, every: int = 0, since: str = "2010-01-01", until: str = "2099-12-31",
           against: Optional[str] = None) -> None:
    e = inputs(read, source, since, until)
    print(f"\n== {source}: size, bp\n{pd.Series(size(e)).round(2).to_string()}")
    print(f"\n== settlement\n{pd.Series(settlement(e)).round(3).to_string()}")
    errors = realised_errors(e)
    print(f"\n== precision\n{precision(errors).round(2).to_string()}")
    print(f"correlation of two expiries of one session: {shared_in_session(errors[errors['days'] > 7]):.2f}")
    c = with_curves(e)
    target = neighbours(c)
    for lo, hi in ((1.5, 60), (1.5, 14), (14, 30), (30, 60)):
        t = target[(target["days"] > lo) & (target["days"] < hi)]
        table = remedies(t).join(own_error(t).add_suffix(" (bp of rate)"))
        print(f"\n== remedies, {lo} to {hi} days, {len(t)} targets\n{table.round(2).to_string()}")
    if against:
        t = same_session(c, inputs(read, against, since, until))
        print(f"\n== remedies against {against}'s quotes of the same sessions, {t['date'].nunique()} sessions, "
              f"{len(t)} targets\n{remedies(t).round(2).to_string()}")
        both = realised_errors(e).merge(realised_errors(inputs(read, against, since, until)), on=KEY)
        print(f"rank correlation of the two vendors' errors on one expiry: "
              f"{both['error_x'].corr(both['error_y'], method='spearman'):.2f}")
    print(f"\n== sd of the daily change of the 14-day rate, bp\n{noise(c).round(1).to_string()}")
    if every:
        q = quotes(read, source, errors, every)
        level, tilt = robust_sd(q["level"]), robust_sd(q["tilt"])
        print(f"\n== quotes: {len(q)} expiries of {q['date'].nunique()} sessions\n"
              f"wings against the near strikes, bp of the index: level sd {level:.2f}, tilt sd {tilt:.2f}\n"
              "error of the free fit, bp of DF: "
              + ", ".join(f"{name} {robust_sd(q[name]):.2f}" for name in FITS) + "\n"
              f"one tick (0.05) from one strike sd to the other: {(0.05 / q['strike sd']).median() * 1e4:.1f} bp of DF")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--source", choices=SOURCES, required=True)
    parser.add_argument("--quotes", type=int, default=0, metavar="N", help="also read the chains of one session in N")
    parser.add_argument("--against", choices=SOURCES, help="also compare the curves on this source's quotes")
    parser.add_argument("--since", type=lambda s: str(date.fromisoformat(s)), default="2010-01-01")
    parser.add_argument("--until", type=lambda s: str(date.fromisoformat(s)), default="2099-12-31")
    args = parser.parse_args()
    report(database, args.source, args.quotes, args.since, args.until, args.against)


if __name__ == "__main__":
    main()
