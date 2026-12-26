"""The acceptance checks of the option chain history (#50, #51), on rows in
the shape of `options.chain_history`.

Measured, never repaired: a loader stores what its source gives, and these
say how much of it holds.

- **Sessions**: each (source, ticker) has a day per NYSE session from its
  first to its last day, or the session is listed as missing.
- **Crossed quotes**: rows with bid > ask, both quoted (ask > 0).
- **Strikes off the grid**: rows whose strike no listed contract can have
  (`options/strikes.py`, #124).
- **SPX and SPXW**: on every standard monthly expiry (the third Friday, the
  session before when that Friday is a holiday), the ^SPX chain of the
  week before it has the expiry under both roots, SPX (AM-settled) and
  SPXW (PM-settled).
- **Put-call parity**, per day: each (root, expiry) from 1 to
  `PARITY_MAX_DAYS` days is fitted with a free forward and discount
  (`options/parity.py`, as `options-chain-iv` does), and its robust
  dispersion compared with its median bid/ask half-band. A day **violates
  parity beyond the spread** when the median of that ratio over its expiries
  is above 1, the threshold at which `options-chain-iv` rejects an expiry
  (`MAX_PARITY_DISPERSION`). On American options (the ETFs) European
  parity holds only where neither side is worth exercising early: their
  expiries are taken to `AMERICAN_MAX_DAYS` only, and fitted on the strikes
  at or below the forward only, where the put is out of the money (#74).
  Above the forward, the in-the-money put carries an early exercise
  premium, about the interest on the strike to expiry, which bends C - P
  away from the line: at the 2023-2025 rates it exceeds SPY's half-band on
  enough expiries to flag 7.7 % of ThetaData's SPY days, none of which
  breaks parity on the strikes below the forward. Below the forward the
  in-the-money call is worth exercising only before an ex-date: on
  ThetaData's SPY, QQQ and IWM, 3 of the 3,112 expiries spanning one break
  parity there.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from typing import Dict, Iterable, List, Optional

import numpy as np
import pandas as pd
import pandas_market_calendars as market_calendars

from . import parity, strikes

#: Expiries fitted, in calendar days from the quote date.
PARITY_MAX_DAYS = 60
AMERICAN_MAX_DAYS = 30
#: The tickers whose options are European.
EUROPEAN = {"^SPX", "^XSP"}
#: A day violates parity when the median ratio of its expiries' dispersion
#: to their half-band is above this (options_chain_iv.MAX_PARITY_DISPERSION).
MAX_RATIO = 1.0


def third_friday(year: int, month: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(4 - first.weekday()) % 7 + 14)


def day_stats(frame: pd.DataFrame) -> List[dict]:
    """One row per (source, ticker, date) of `frame`: counts, the parity
    measure and which roots quote the next standard monthly expiry."""
    out = []
    for (source, ticker, day), rows in frame.groupby(["source", "ticker", "date"], sort=True):
        bid = pd.to_numeric(rows["bid"], errors="coerce")
        ask = pd.to_numeric(rows["ask"], errors="coerce")
        stat = {
            "source": source, "ticker": ticker, "date": day, "rows": len(rows),
            "crossed": int(((bid > ask) & (ask > 0)).sum()),
            "two_sided": int(((bid > 0) & (ask > 0)).sum()),
            "off_grid": int(strikes.off_grid_rows(rows).sum()),
        }
        stat.update(_parity(rows, day, ticker in EUROPEAN))
        stat.update(_monthly_roots(rows, day))
        out.append(stat)
    return out


def _parity(rows: pd.DataFrame, day: date, european: bool) -> dict:
    limit = PARITY_MAX_DAYS if european else AMERICAN_MAX_DAYS
    days = (pd.to_datetime(rows["expiry"]) - pd.Timestamp(day)).dt.days
    near = rows[(days >= 1) & (days <= limit)]
    ratios, pairs, violations = [], 0, 0
    for _, group in near.groupby(["root", "expiry"]):
        chain = group[["option_type", "strike", "bid", "ask"]].astype({"strike": float})
        if not european:
            chain = _puts_out_of_the_money(chain)
        fit = parity.fit(chain)
        if fit is None or not np.isfinite(fit.forward) or not fit.half_band > 0:
            continue
        ratios.append(fit.dispersion / fit.half_band)
        pairs += fit.n_pairs
        violations += fit.bound_violations
    return {
        "parity_expiries": len(ratios),
        "parity_ratio": float(np.median(ratios)) if ratios else None,
        "parity_pairs": pairs,
        "parity_bound_violations": violations,
    }


def _puts_out_of_the_money(chain: pd.DataFrame) -> pd.DataFrame:
    """The strikes at or below the forward's first guess (where C - P
    crosses zero), where an American put is out of the money and carries no
    early exercise premium."""
    both = parity.pairs(chain)
    if both.empty:
        return chain
    forward = parity.first_forward(both)
    return chain[chain["strike"] <= forward]


def monthly_expiry(year: int, month: int) -> date:
    """The standard monthly expiry: the third Friday, or the session before
    it when that Friday is an NYSE holiday."""
    day = third_friday(year, month)
    while day not in _sessions(day.year):
        day -= timedelta(days=1)
    return day


@lru_cache(maxsize=None)
def _sessions(year: int) -> frozenset:
    days = market_calendars.get_calendar("NYSE").valid_days(f"{year}-01-01", f"{year}-12-31")
    return frozenset(d.date() for d in days)


def _monthly_roots(rows: pd.DataFrame, day: date) -> dict:
    """The next standard monthly expiry after `day` within 7 days, and the
    roots that quote it."""
    for year, month in ((day.year, day.month), (day.year + (day.month == 12), day.month % 12 + 1)):
        expiry = monthly_expiry(year, month)
        if day < expiry <= day + timedelta(days=7):
            roots = sorted(set(rows.loc[pd.to_datetime(rows["expiry"]).dt.date == expiry, "root"]))
            return {"monthly_expiry": expiry, "monthly_roots": ",".join(roots)}
    return {"monthly_expiry": None, "monthly_roots": None}


@dataclass
class Summary:
    source: str
    ticker: str
    first: date
    last: date
    days: int
    sessions: int
    missing: List[date]
    rows: int
    crossed: int
    two_sided: int
    parity_days: int
    parity_violating_days: int
    parity_pairs: int
    parity_bound_violations: int
    monthly_expiries: int
    monthly_both_roots: int
    monthly_roots_seen: Dict[str, int]
    #: The sessions with strikes off the listed grid, and how many rows each.
    off_grid: Dict[date, int]


def summarize(stats: pd.DataFrame, sessions: Iterable[date]) -> List[Summary]:
    """Per (source, ticker), the figures of the PR and of #51's acceptance."""
    sessions = sorted(sessions)
    out = []
    for (source, ticker), group in stats.groupby(["source", "ticker"], sort=True):
        first, last = min(group["date"]), max(group["date"])
        expected = [d for d in sessions if first <= d <= last]
        present = set(group["date"])
        fitted = group[group["parity_ratio"].notna()]
        monthly = group[group["monthly_expiry"].notna()]
        per_expiry: Dict[date, set] = {}
        for row in monthly.itertuples():
            per_expiry.setdefault(row.monthly_expiry, set()).update(r for r in (row.monthly_roots or "").split(",") if r)
        seen: Dict[str, int] = {}
        for roots in per_expiry.values():
            key = "+".join(sorted(roots)) or "none"
            seen[key] = seen.get(key, 0) + 1
        out.append(Summary(
            source=source, ticker=ticker, first=first, last=last, days=len(present), sessions=len(expected),
            missing=[d for d in expected if d not in present],
            rows=int(group["rows"].sum()), crossed=int(group["crossed"].sum()),
            two_sided=int(group["two_sided"].sum()),
            parity_days=len(fitted), parity_violating_days=int((fitted["parity_ratio"] > MAX_RATIO).sum()),
            parity_pairs=int(group["parity_pairs"].sum()),
            parity_bound_violations=int(group["parity_bound_violations"].sum()),
            monthly_expiries=len(per_expiry),
            monthly_both_roots=sum(1 for r in per_expiry.values() if {"SPX", "SPXW"} <= r),
            monthly_roots_seen=seen,
            off_grid={r.date: int(r.off_grid) for r in group[group["off_grid"] > 0].itertuples()},
        ))
    return out


def share(part: int, whole: int) -> Optional[float]:
    return part / whole if whole else None
