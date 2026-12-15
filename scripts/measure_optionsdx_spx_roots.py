"""The evidence behind OptionsDX's SPX root rule (#73), from the stored rows.

OptionsDX's files have one row per strike on a third-Friday expiry S from
late 2016, although SPX (AM-settled) and SPXW (PM-settled) are both listed.
This script measures which of the two the rows are, on the quote dates
before S, and prints counts and ratios only (no prices):

1. **Overlap** (2023-06 to 2023-12, where ThetaData has both roots): per
   expiry, the share of the file's (type, strike) keys found under each
   root, and on each of the last eight sessions before S whether the
   file's at-the-money straddle is nearer SPX's or SPXW's (log ratio, at
   the file's at-the-money strike).
2. **Term structure**, without a reference: on the four sessions before S,
   f = (w(S) - w_PM(n-1)) / (w_PM(n) - w_PM(n-1)), with w the at-the-money
   total variance, n the sessions from the quote date to S and w_PM the PM
   weeklies' curve interpolated in sessions (Monday, Wednesday and Friday
   expiries only, as in the earlier years). A PM expiry has f near 1, an
   AM one near 0.5. Calibrated on ThetaData's monthlies (both roots known),
   then applied to OptionsDX's; an expiry is resolved when the AM reading
   is at least 100 times likelier than the PM one (normal fits of the
   per-expiry means).

    python scripts/measure_optionsdx_spx_roots.py        # PG* variables, read-only
"""

from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np
import pandas as pd
import psycopg

from data_ingest.config import dsn
from data_ingest.sources._chain_history import nyse_sessions
from data_ingest.sources.chain_history_optionsdx import AMBIGUOUS_ROOT, monthly_settlement

QUERY = ("SELECT date, expiry, root, option_type, strike, bid, ask FROM options.chain_history "
         "WHERE source = %s AND date = %s AND ticker = '^SPX' AND expiry <= %s")


def chain(conn, source: str, day: date, until: date) -> pd.DataFrame:
    cur = conn.execute(QUERY, (source, day, until))
    frame = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])
    frame["mid"] = ((frame["bid"] + frame["ask"]) / 2).where((frame["bid"] > 0) & (frame["ask"] > 0))
    return frame


def calls_and_puts(rows: pd.DataFrame) -> pd.DataFrame:
    wide = rows.pivot_table(index="strike", columns="option_type", values="mid")
    return wide.dropna() if {"call", "put"} <= set(wide.columns) else pd.DataFrame(columns=["call", "put"])


def atm_strike(rows: pd.DataFrame) -> float:
    wide = calls_and_puts(rows)
    return (wide["call"] - wide["put"]).abs().idxmin() if len(wide) >= 3 else math.nan


def straddle(rows: pd.DataFrame, strike: float) -> float:
    wide = calls_and_puts(rows)
    return wide.loc[strike, "call"] + wide.loc[strike, "put"] if strike in wide.index else math.nan


def atm_variance(rows: pd.DataFrame) -> float:
    """Total variance from the straddle at the strike where call and put are
    nearest, over the forward that strike's parity gives."""
    strike = atm_strike(rows)
    if not np.isfinite(strike):
        return math.nan
    wide = calls_and_puts(rows)
    call, put = wide.loc[strike, "call"], wide.loc[strike, "put"]
    return ((call + put) / (math.sqrt(2 / math.pi) * (strike + call - put))) ** 2


def sessions_before(settlement: date, count: int) -> list:
    return [s for s in nyse_sessions(settlement - timedelta(days=14), settlement) if s < settlement][-count:]


def position(rows: pd.DataFrame, day: date, settlement: date, roots: tuple) -> float:
    """f of the module docstring for the S expiry under `root`."""
    sessions = nyse_sessions(day, settlement + timedelta(days=40))
    count = {e: sum(1 for s in sessions if day < s <= e) for e in rows["expiry"].unique()}
    weeklies = rows[(rows["root"] == "SPXW") & (rows["expiry"] != settlement) & (rows["expiry"] > day)
                    & rows["expiry"].map(lambda e: e.weekday() in (0, 2, 4))]
    curve = {count[e]: atm_variance(g) for e, g in weeklies.groupby("expiry")}
    curve = {n: w for n, w in curve.items() if np.isfinite(w)}
    curve[0] = 0.0
    n = sum(1 for s in sessions if day < s <= settlement)
    below, above = [k for k in curve if k <= n - 1], [k for k in curve if k >= n]
    if not below or not above or min(above) - max(below) > 4:
        return math.nan
    b, a = max(below), min(above)

    def line(x):
        return curve[b] + (curve[a] - curve[b]) * (x - b) / (a - b)

    low, high = line(n - 1), line(n)
    target = rows[rows["root"].isin(roots) & (rows["expiry"] == settlement)]
    return (atm_variance(target) - low) / (high - low) if high > low else math.nan


def overlap(conn) -> None:
    print("1. Overlap with ThetaData (expiry, keys found under SPX, under SPXW, of the last eight sessions "
          "those whose straddle is nearer SPX's)")
    for month in range(6, 13):
        s = monthly_settlement(2023, month)
        keys = found_am = found_pm = 0
        nearer, days = [0, 0], [0, 0]
        for day in nyse_sessions(date(2023, 6, 1), s):
            if day >= s:
                continue
            x, t = chain(conn, "optionsdx", day, s), chain(conn, "thetadata", day, s)
            x, t = x[x["expiry"] == s], t[t["expiry"] == s]
            own = set(zip(x["option_type"], x["strike"]))
            keys += len(own)
            found_am += len(own & set(zip(*t[t["root"] == "SPX"][["option_type", "strike"]].T.values)))
            found_pm += len(own & set(zip(*t[t["root"] == "SPXW"][["option_type", "strike"]].T.values)))
            if day in sessions_before(s, 8):
                strike = atm_strike(x)
                sx, sa, sp = (straddle(x, strike), straddle(t[t["root"] == "SPX"], strike),
                              straddle(t[t["root"] == "SPXW"], strike))
                if not np.isfinite([sx, sa, sp]).all():
                    continue
                near_am = abs(math.log(sx / sa)) < abs(math.log(sx / sp))
                for i, last in enumerate((8, 4)):
                    if day in sessions_before(s, last):
                        days[i] += 1
                        nearer[i] += near_am
        print(f"   {s}: {found_am}/{keys}, {found_pm}/{keys}, {nearer[0]}/{days[0]} (last four: {nearer[1]}/{days[1]})")


def term_structure(conn) -> None:
    truth, rows = [], []
    for year, month in [(y, m) for y in range(2016, 2027) for m in range(1, 13)]:
        s = monthly_settlement(year, month)
        if (2023, 6) <= (year, month) <= (2026, 11):
            for day in sessions_before(s, 4):
                c = chain(conn, "thetadata", day, s + timedelta(days=21))
                truth.append({"S": s, "AM": position(c, day, s, ("SPX",)), "PM": position(c, day, s, ("SPXW",))})
        if (2016, 9) <= (year, month) <= (2023, 12):
            for day in sessions_before(s, 4):
                c = chain(conn, "optionsdx", day, s + timedelta(days=21))
                # Before or after the reload of #73: either root.
                rows.append({"S": s, "f": position(c, day, s, (AMBIGUOUS_ROOT, "SPX"))})
    truth = pd.DataFrame(truth).groupby("S")[["AM", "PM"]].mean()
    file = pd.DataFrame(rows).groupby("S")["f"].mean()
    am, pm = truth["AM"], truth["PM"]
    print(f"2. Term structure: ThetaData AM mean {am.mean():.2f} (sd {am.std():.2f}, max {am.max():.2f}), "
          f"PM mean {pm.mean():.2f} (sd {pm.std():.2f}, min {pm.min():.2f}), {len(truth)} expiries")

    def log_density(x, mean, sd):
        return -0.5 * ((x - mean) / sd) ** 2 - math.log(sd)

    ratio = file.map(lambda f: log_density(f, am.mean(), am.std()) - log_density(f, pm.mean(), pm.std()))
    print(f"   OptionsDX: {len(file)} expiries, median f {file.median():.2f}; "
          f"AM at least 100 times likelier on {(ratio >= math.log(100)).sum()}")
    for s, f in file.items():
        if not ratio[s] >= math.log(100):
            note = " (settled by the overlap)" if s >= date(2023, 6, 1) else ""
            print(f"   unresolved {s}: f {f:.2f}, log likelihood ratio {ratio[s]:.1f}{note}")


def main() -> None:
    with psycopg.connect(dsn()) as conn:
        overlap(conn)
        term_structure(conn)


if __name__ == "__main__":
    main()
