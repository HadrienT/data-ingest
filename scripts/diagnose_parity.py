"""What the parity failures of the stored option chains are made of (#83, #117, #120).

Reads the database only, in read-only sessions, four queries at once at most.
Prints counts, ratios and basis points as Markdown, no price: the output can go
in an issue.

    python scripts/diagnose_parity.py                 # every section (PG* variables)
    python scripts/diagnose_parity.py --section spx   # one of them

`versions`: how many (source, ticker, session) each method version computed.

`etf` (#83): the sessions of OptionsDX's SPY and QQQ that violate parity as
`history_checks` defines it (expiries of 1 to 30 days, strikes at or below the
forward, the median ratio of the dispersion to the half-band above 1). Each is
compared with a control, the last session before it that does not, and with the
GitHub mirror's quotes of the same contracts and session. What tells the causes
apart:
- *other moment*: the two vendors' forwards differ, their dispersions do not;
- *stale legs*: more quotes near the money equal to the previous session's;
- *early exercise*: the expiries span an ex-date;
- *tight quotes*: the half-band narrows and the dispersion does not widen;
- *one bad leg*: the mids of the calls, or of the puts, leave the mirror's.

`spx` (#120): the ^SPX expiries of 14 days to one year that the checks reject,
against the accepted ones of the same sessions, and of one session in
`--every` elsewhere. The dispersion is in points and is divided by the median
half-band, though the spreads differ by strike. So, for each expiry:
- `points`: that ratio, the rule in force;
- `own`: the usual distance to the line in each pair's own half-spread
  (1.4826 x the median, as `parity.outliers` counts it);
- `near`: the rule's ratio on the strikes within 3 % of the forward;
- the forward's distance to the line, in maturity, between the accepted
  expiries around it, which does not use the expiry's own quotes;
- the share of OTM quotes within 10 % of the money that are off the smile of
  their two neighbours by more than their own half-spread.
A rejected expiry whose last two are those of the accepted ones was rejected
for nothing.

`bounds` (#117): the share of the ETF quotes within 2 % of the forward whose
pair breaks the American bounds at the stored close and at the spot its expiry
implies, one session per `--every` x 3, and of those off the smile.
"""

from __future__ import annotations

import argparse
import multiprocessing
import sys
from datetime import date, timedelta
from typing import List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
import psycopg

from data_ingest.config import dsn
from data_ingest.options import history_checks, option_store, parity

SECTIONS = ("versions", "etf", "spx", "bounds")
WORKERS = 4
NEAR, WING, MONEY = 0.03, 0.10, 0.02
#: The months #120 names.
CLUSTER = (date(2020, 6, 1), date(2021, 1, 31))
#: The schema read; the tests set another.
SCHEMA = "options"
_CONN: Optional[psycopg.Connection] = None


def _connect(schema: str) -> None:
    global _CONN, SCHEMA
    SCHEMA = schema
    _CONN = psycopg.connect(dsn(), autocommit=True)
    _CONN.execute("SET default_transaction_read_only = on")
    _CONN.execute("SET max_parallel_workers_per_gather = 0")


def read(query: str, *params) -> pd.DataFrame:
    cur = _CONN.execute(query.replace("{s}", SCHEMA), params)
    return pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])


def stored(name: str, source: str, ticker: str, first: date, last: date, columns: Sequence[str]) -> pd.DataFrame:
    """The rows of chain_history or chain_history_iv, from where `OPTION_STORE` says."""
    return option_store.rows(_CONN, name, source, ticker, first, last, columns, schema=SCHEMA)


def table(frame: pd.DataFrame) -> str:
    if frame.empty:
        return "None.\n"
    show = [[f"{v:,.3g}" if isinstance(v, float) else str(v) for v in row] for row in frame.itertuples(index=False)]
    return "\n".join(["| " + " | ".join(map(str, frame.columns)) + " |", "|" + "---|" * len(frame.columns),
                      *("| " + " | ".join(row) + " |" for row in show), ""])


# ------------------------------------------------------------------ measures


def off_smile(k: np.ndarray, vol: np.ndarray, vega: np.ndarray, half_spread: np.ndarray) -> np.ndarray:
    """Which quotes, sorted by k, are off the line between their two
    neighbours' vols by more than their own half-spread. NaN at the ends and
    where a vol is missing."""
    out = np.full(len(k), np.nan)
    if len(k) >= 3:
        weight = (k[1:-1] - k[:-2]) / (k[2:] - k[:-2])
        smile = vol[:-2] * (1 - weight) + vol[2:] * weight
        miss = np.abs(vol[1:-1] - smile) * vega[1:-1]
        ok = np.isfinite(miss) & (half_spread[1:-1] > 0)
        out[1:-1][ok] = (miss > half_spread[1:-1])[ok]
    return out


def fit_measures(chain: pd.DataFrame, discount: Optional[float] = None) -> Optional[dict]:
    """The parity measures of one expiry's quotes: see `spx`."""
    fit = parity.fit(chain, discount=discount)
    if fit is None or not np.isfinite(fit.forward) or not fit.half_band > 0:
        return None
    both = parity.pairs(chain)
    strike = both.index.to_numpy(dtype=float)
    log_k = np.abs(np.log(strike / fit.forward))
    residual = parity._mid_diff(both) - fit.discount * (fit.forward - strike)
    half = ((both["ask_c"] - both["bid_c"]) + (both["ask_p"] - both["bid_p"])).to_numpy() / 2.0
    band, near = log_k <= WING, log_k <= NEAR
    unit = 1e4 / (fit.forward * fit.discount)
    return {
        "forward": fit.forward, "discount": fit.discount, "pairs": fit.n_pairs,
        "points": fit.dispersion / fit.half_band,
        "own": 1.4826 * float(np.median(np.abs(residual[band]) / np.maximum(half[band], 1e-12))),
        "near": (parity._robust_sigma(residual[near]) / max(float(np.median(half[near])), 1e-12)
                 if near.sum() >= parity.MIN_PAIRS else np.nan),
        "dispersion_bp": fit.dispersion * unit, "half_band_bp": fit.half_band * unit,
    }


# ----------------------------------------------------------------------- etf


def _etf_chain(source: str, ticker: str, first: date, last: date) -> pd.DataFrame:
    chain = stored("chain_history", source, ticker, first, last,
                   ["date", "expiry", "root", "option_type", "strike", "bid", "ask"])
    days = (pd.to_datetime(chain["expiry"]) - pd.to_datetime(chain["date"])).dt.days
    return chain[days.between(1, history_checks.AMERICAN_MAX_DAYS)].reset_index(drop=True)


def etf_ratios(work: Tuple[str, date, date]) -> List[tuple]:
    """(ticker, session, ratio) of OptionsDX's sessions from `first` to `last`."""
    ticker, first, last = work
    chain = _etf_chain("optionsdx", ticker, first, last)
    return [(ticker, day, history_checks._parity(rows, day, False)["parity_ratio"]) for day, rows in chain.groupby("date")]


def _near_money(chain: pd.DataFrame, forward: float) -> pd.DataFrame:
    return chain[np.abs(np.log(chain["strike"].astype(float) / forward)) <= 0.05]


def etf_session(work: Tuple[str, date, bool]) -> Optional[dict]:
    ticker, day, violates = work
    ours, mirror = _etf_chain("optionsdx", ticker, day, day), _etf_chain("github-mirror", ticker, day, day)
    ex_dates = list(read("SELECT ex_date FROM prices.dividends WHERE ticker = %s AND ex_date > %s AND ex_date <= %s",
                         ticker, day, day + timedelta(days=31))["ex_date"]) if _exists("prices.dividends") else []
    before = read("SELECT max(date) AS day FROM {s}.chain_history_loads WHERE source = 'optionsdx' AND ticker = %s "
                  "AND date < %s", ticker, day)["day"].iloc[0]
    previous = _etf_chain("optionsdx", ticker, before, before) if before else ours.iloc[:0]
    key = ["expiry", "root", "option_type", "strike"]
    rows = []
    for expiry, group in ours.groupby("expiry"):
        quoted = group[["option_type", "strike", "bid", "ask"]]
        got = fit_measures(history_checks._puts_out_of_the_money(quoted))
        if got is None:
            continue
        got["ex_date"] = any(d <= expiry for d in ex_dates)
        other = mirror[mirror["expiry"] == expiry]
        theirs = fit_measures(history_checks._puts_out_of_the_money(other[["option_type", "strike", "bid", "ask"]])) \
            if len(other) else None
        near = _near_money(group, got["forward"])
        near = near[(near["bid"] > 0) & (near["ask"] > near["bid"])]
        old = near.merge(previous[key + ["bid", "ask"]], on=key, suffixes=("", "_old"))
        got["same_as_previous"] = float(((old["bid"] == old["bid_old"]) & (old["ask"] == old["ask_old"])).mean()) if len(old) else np.nan
        if theirs is not None:
            got["mirror_points"], got["mirror_dispersion_bp"] = theirs["points"], theirs["dispersion_bp"]
            got["mirror_half_band_bp"] = theirs["half_band_bp"]
            got["forward_gap_bp"] = abs(np.log(got["forward"] / theirs["forward"])) * 1e4
            same = near.merge(other[key + ["bid", "ask"]], on=key, suffixes=("", "_m"))
            miss = ((same["bid"] + same["ask"]) - (same["bid_m"] + same["ask_m"])) / (same["ask"] - same["bid"])
            for side in ("call", "put"):
                got[f"{side}_off_mirror"] = float(miss[same["option_type"] == side].abs().median())
        rows.append(got)
    if not rows:
        return None
    frame = pd.DataFrame(rows)
    return {"ticker": ticker, "date": day, "violates": violates, "expiries": len(frame),
            "ex_date": float(frame["ex_date"].mean()),
            **{c: float(frame[c].median()) if c in frame else np.nan for c in ETF_COLUMNS}}


ETF_COLUMNS = ["points", "own", "near", "dispersion_bp", "half_band_bp", "mirror_points", "mirror_dispersion_bp",
               "mirror_half_band_bp", "forward_gap_bp", "same_as_previous", "call_off_mirror", "put_off_mirror"]


def etf(pool, args) -> str:
    spans = read("SELECT ticker, min(date) AS first, max(date) AS last FROM {s}.chain_history_loads "
                 "WHERE source = 'optionsdx' AND ticker = ANY(%s) GROUP BY 1", ["SPY", "QQQ"])
    work = [(r.ticker, p.start_time.date(), p.end_time.date()) for r in spans.itertuples()
            for p in pd.period_range(r.first, r.last, freq="M")]
    ratios = pd.DataFrame([row for rows in pool.imap_unordered(etf_ratios, work) for row in rows],
                          columns=["ticker", "date", "ratio"]).dropna().sort_values(["ticker", "date"])
    lines = ["## etf (#83): OptionsDX's SPY and QQQ", ""]
    if ratios.empty:
        return "\n".join([*lines, "No session.\n"])
    ratios["violates"] = ratios["ratio"] > history_checks.MAX_RATIO
    sessions = []
    for ticker, group in ratios.groupby("ticker"):
        clean = list(group.loc[~group["violates"], "date"])
        for day in group.loc[group["violates"], "date"]:
            sessions.append((ticker, day, True))
            earlier = [d for d in clean if d < day]
            if earlier:
                sessions.append((ticker, earlier[-1], False))
    year = pd.to_datetime(ratios["date"]).dt.year
    lines += [table(ratios.groupby(["ticker", year.rename("year")])["violates"].agg(sessions="size", violating="sum")
                    .reset_index())]
    got = pd.DataFrame([r for r in pool.imap_unordered(etf_session, sorted(set(sessions))) if r])
    if got.empty:
        return "\n".join([*lines, "No session violates parity.\n"])
    got = got.sort_values(["ticker", "date"])
    lines += ["Medians over the sessions, of the medians over each session's expiries. `ex_date`: the share of the "
              "expiries that span one. `call_off_mirror`: |our mid - the mirror's| in our half-spreads.", ""]
    flat = got.groupby(["ticker", "violates"])[["ex_date", *ETF_COLUMNS]].median()
    flat.insert(0, "sessions", got.groupby(["ticker", "violates"]).size())
    lines += [table(flat.reset_index()), "The violating sessions, one by one:", "",
              table(got[got["violates"]].drop(columns="violates"))]
    return "\n".join(lines)


# ----------------------------------------------------------------------- spx


def _vols(source: str, ticker: str, day: date, width: float) -> pd.DataFrame:
    """The usable vols of a session within `width` of the money, by moneyness."""
    vols = stored("chain_history_iv", source, ticker, day, day,
                  ["expiry", "root", "strike", "ttm", "log_moneyness", "implied_vol", "vega", "bid", "ask", "flags"])
    vols = vols[((vols["flags"].astype("int64") & 193) == 0) & (vols["log_moneyness"].astype(float).abs() <= width)]
    vols = vols.assign(k=vols["log_moneyness"], half=(vols["ask"] - vols["bid"]) / 2)
    return vols.sort_values("k", kind="stable", ignore_index=True)


def spx_session(work: Tuple[str, date, str]) -> List[dict]:
    """The measures of the 14-day to one-year expiries of one session."""
    source, day, group = work
    expiries = read("SELECT expiry, root, ttm, forward, discount, status, rejection_reason AS reason "
                    "FROM {s}.chain_history_iv_expiries WHERE source = %s AND ticker = '^SPX' AND date = %s "
                    "AND forward IS NOT NULL AND ttm BETWEEN 13.5 / 365 AND 1.0 ORDER BY ttm", source, day)
    if expiries.empty:
        return []
    chain = stored("chain_history", source, "^SPX", day, day, ["expiry", "root", "option_type", "strike", "bid", "ask"])
    chain = chain[chain["expiry"].between(expiries["expiry"].min(), expiries["expiry"].max())]
    chains = dict(list(chain.groupby(["root", "expiry"])))
    vols = _vols(source, "^SPX", day, WING)
    vols = vols[vols["ttm"].between(13.5 / 365, 1.0)]
    smiles = dict(list(vols.groupby(["root", "expiry"])))
    out = []
    for i, row in expiries.iterrows():
        rows = chains.get((row["root"], row["expiry"]))
        got = fit_measures(rows, discount=row["discount"]) if rows is not None else None
        if got is None:
            continue
        # The forward the accepted expiries around it give, linear in maturity.
        others = expiries[(expiries["status"] == "accepted") & (expiries.index != i)]
        gap = np.nan
        if len(others) and others["ttm"].min() <= row["ttm"] <= others["ttm"].max():
            gap = abs(np.log(got["forward"]) - np.interp(row["ttm"], others["ttm"], np.log(others["forward"]))) * 1e4
        smile = smiles.get((row["root"], row["expiry"]))
        off = off_smile(*(smile[c].to_numpy(dtype=float) for c in ("k", "implied_vol", "vega", "half"))) \
            if smile is not None else np.array([])
        out.append({**got, "source": source, "date": day, "group": group, "status": row["status"], "reason": row["reason"],
                    "forward_gap_bp": gap, "off_smile": float(np.nanmean(off)) if np.isfinite(off).any() else np.nan})
    return out


def spx(pool, args) -> str:
    affected = {(r.source, r.date) for r in read(
        "SELECT DISTINCT source, date FROM {s}.chain_history_iv_expiries WHERE ticker = '^SPX' AND status = 'rejected' "
        "AND rejection_reason IN ('parity_dispersion', 'parity_bounds', 'wide_parity_band') "
        "AND ttm BETWEEN 13.5 / 365 AND 1.0").itertuples()}
    every = [(r.source, r.date) for r in read(
        "SELECT source, date FROM {s}.chain_history_iv_loads WHERE ticker = '^SPX' ORDER BY 1, 2").itertuples()]
    clean = [s for s in every if s not in affected][::args.every]
    work = [(*s, "2020-06 to 2021-01" if CLUSTER[0] <= s[1] <= CLUSTER[1] else "other affected") for s in sorted(affected)]
    work += [(*s, "sample of the rest") for s in clean]
    found = pd.DataFrame([row for rows in pool.imap_unordered(spx_session, work, chunksize=2) for row in rows])
    lines = ["## spx (#120): ^SPX expiries of 14 days to one year", "", f"{len(affected)} affected sessions, "
             f"{len(clean)} of the others.", ""]
    if found.empty:
        return "\n".join([*lines, "No expiry.\n"])
    found["verdict"] = found["reason"].fillna("accepted")
    columns = ["points", "own", "near", "dispersion_bp", "half_band_bp", "forward_gap_bp", "off_smile"]

    def summary(frame: pd.DataFrame, by: Sequence[str]) -> str:
        grouped = frame.groupby(list(by))
        flat = grouped[columns].median()
        flat["forward_gap_bp p90"] = grouped["forward_gap_bp"].quantile(0.9)
        flat.insert(0, "expiries", grouped.size())
        return table(flat.reset_index())

    lines += ["Medians over the expiries.", "", summary(found, ["source", "group", "verdict"])]
    tried = found[found["verdict"].isin(["accepted", "parity_dispersion"])]
    for rule in ("own", "near"):
        verdict = np.where(tried[rule] <= 1.0, "passes", "fails")
        lines += [f"If the dispersion rule were `{rule}` <= 1 instead of `points` <= 1:", "",
                  summary(tried.assign(**{f"by {rule}": verdict}), ["group", "verdict", f"by {rule}"])]
    return "\n".join(lines)


# -------------------------------------------------------------------- bounds


def bounds_session(work: Tuple[str, str, date]) -> Optional[dict]:
    source, ticker, day = work
    where = "WHERE source = %s AND ticker = %s AND date = %s"
    expiries = read("SELECT expiry, ttm, forward, discount, spot, implied_rate, parity_forward, method_version "
                    f"FROM {{s}}.chain_history_iv_expiries {where} AND status = 'accepted' AND parity_forward IS NOT NULL",
                    source, ticker, day)
    if expiries.empty:
        return None
    chain = stored("chain_history", source, ticker, day, day, ["expiry", "option_type", "strike", "bid", "ask"])
    cash = read(f"SELECT ttm, amount FROM {{s}}.chain_history_iv_dividends {where}", source, ticker, day)
    vols = _vols(source, ticker, day, 0.03)
    chains, smiles = dict(list(chain.groupby("expiry"))), dict(list(vols.groupby("expiry")))
    total = {"quotes": 0, "stored": 0, "at_close": 0, "at_implied": 0, "judged": 0, "bad": 0, "bad_at_close": 0,
             "bad_at_implied": 0}
    for e in expiries.itertuples():
        smile = smiles.get(e.expiry)
        if smile is None or e.expiry not in chains:
            continue
        both = parity.pairs(chains[e.expiry])
        strike = both.index.to_numpy(dtype=float)
        paid = cash[cash["ttm"] <= e.ttm]
        pv = float((paid["amount"] * np.exp(-e.implied_rate * paid["ttm"])).sum())
        held = e.forward * e.discount / (e.spot - pv)  # exp(-qT), q what the shares' payment adds
        high, low = (both["ask_c"] - both["bid_p"]).to_numpy(), (both["bid_c"] - both["ask_p"]).to_numpy()

        def broken(spot: float) -> np.ndarray:
            return strike[(high < spot * held - pv - strike) | (low > spot - strike * e.discount)]

        # F is proportional to S - PV(D).
        implied = (e.spot - pv) * e.parity_forward / e.forward + pv
        bad = off_smile(*(smile[c].to_numpy(dtype=float) for c in ("k", "implied_vol", "vega", "half")))
        near = smile["k"].abs().to_numpy() <= MONEY
        k = smile["strike"].to_numpy(dtype=float)
        close, own = np.isin(k, broken(e.spot)), np.isin(k, broken(implied))
        for name, mask in (("quotes", near), ("stored", near & ((smile["flags"].to_numpy() & 16) != 0)),
                           ("at_close", near & close), ("at_implied", near & own), ("judged", near & np.isfinite(bad)),
                           ("bad", near & (bad == 1)), ("bad_at_close", near & (bad == 1) & close),
                           ("bad_at_implied", near & (bad == 1) & own)):
            total[name] += int(mask.sum())
    return {"source": source, "ticker": ticker, **total}


def bounds(pool, args) -> str:
    loads = read("SELECT source, ticker, date FROM {s}.chain_history_iv_loads WHERE ticker <> '^SPX' ORDER BY 1, 2, 3")
    work = [(r.source, r.ticker, r.date) for _, g in loads.groupby(["source", "ticker"])
            for r in g.iloc[::args.every * 3].itertuples()]
    found = pd.DataFrame([r for r in pool.imap_unordered(bounds_session, work) if r])
    lines = ["## bounds (#117): ETF quotes within 2 % of the forward, accepted expiries", ""]
    if found.empty:
        return "\n".join([*lines, "No session.\n"])
    sums = found.groupby(["source", "ticker"]).sum()
    share = pd.DataFrame({
        "sessions": found.groupby(["source", "ticker"]).size(), "quotes": sums["quotes"],
        "bit 16 stored, %": 100 * sums["stored"] / sums["quotes"],
        "at the close, %": 100 * sums["at_close"] / sums["quotes"],
        "at the implied spot, %": 100 * sums["at_implied"] / sums["quotes"],
        "off the smile, %": 100 * sums["bad"] / sums["judged"],
        "of those, found at the close, %": 100 * sums["bad_at_close"] / sums["bad"],
        "found at the implied spot, %": 100 * sums["bad_at_implied"] / sums["bad"]})
    return "\n".join([*lines, table(share.reset_index())])


# ---------------------------------------------------------------------- main


def _exists(name: str) -> bool:
    return bool(read("SELECT to_regclass(%s) IS NOT NULL AS found", name)["found"].iloc[0])


def versions(pool, args) -> str:
    lines = ["## versions", ""]
    for name, source in (("chain_iv_loads", "NULL::text"), ("chain_history_iv_loads", "source")):
        if _exists(f"{SCHEMA}.{name}"):
            lines += [f"`{name}`:", "", table(read(
                f"SELECT {source} AS source, ticker = '^SPX' OR ticker = '^XSP' AS index, method_version, count(*) AS loads, "
                f"min(date) AS first, max(date) AS last FROM {{s}}.{name} GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"))]
    return "\n".join(lines)


def main(argv=None, schema: str = SCHEMA) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--section", action="append", choices=SECTIONS, help="default: all")
    parser.add_argument("--every", type=int, default=21, help="one session in this many, where a sample is read")
    args = parser.parse_args(argv)
    # Started before this process connects: a connection does not cross a fork.
    with multiprocessing.get_context("fork").Pool(WORKERS, initializer=_connect, initargs=(schema,)) as pool:
        _connect(schema)
        for section in args.section or SECTIONS:
            print(globals()[section](pool, args), flush=True)
            print(f"{section} done", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
