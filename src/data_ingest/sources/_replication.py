"""What the replicated factors (`bab-factor`, `tsmom-factor`) share: the
risk-free rate, the month ends, compounding, and the reads of the tables they
are computed from.

Leading underscore so the registry's auto-discovery skips this module. The
method of each factor, and where it departs from its paper, is in
docs/replicated-factors.md.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Iterable, Optional, Sequence

import numpy as np
import pandas as pd

logger = logging.getLogger("data_ingest.replication")

#: The FRED series the risk-free rate is read from: the 3-month Treasury bill,
#: secondary market, discount basis, in percent. The one-month bill the papers
#: use (DTB4WK) starts in July 2001, after the first prices stored.
RF_SERIES = "DTB3"
#: Days to maturity of the bill, for the discount-to-yield conversion.
RF_BILL_DAYS = 91
#: The view of the current FRED vintage.
FRED_LATEST = "macro.fred_series_latest"


def bill_yield(discount_pct: pd.Series) -> pd.Series:
    """A Treasury bill's discount rate (percent) as its bond-equivalent
    yield (decimal): 365 d / (360 - n d)."""
    d = discount_pct / 100.0
    return 365.0 * d / (360.0 - RF_BILL_DAYS * d)


def daily_rf(discount_pct: pd.Series, days: Sequence) -> pd.Series:
    """The risk-free return of each period (previous day, day] of `days`.

    The rate earned over a period is the one known at its start, the last
    published on or before the previous day, accrued over the calendar days
    of the period: no rate is read before it was published. The first day
    has no previous one and earns nothing. NaN before the first rate.
    """
    index = pd.DatetimeIndex(pd.to_datetime(list(days))).sort_values()
    rates = bill_yield(discount_pct.dropna().sort_index())
    rates.index = pd.DatetimeIndex(pd.to_datetime(rates.index))
    known = rates.reindex(rates.index.union(index)).ffill().reindex(index)
    previous = known.shift(1)
    gap = pd.Series(index, index=index).diff().dt.days
    out = previous * gap / 365.0
    if len(out):
        out.iloc[0] = 0.0
    return out


def compound(returns: pd.Series) -> float:
    """The return of a run of returns, NaN if one is missing or there are none."""
    if returns.empty or returns.isna().any():
        return float("nan")
    return float(np.prod(1.0 + returns.to_numpy()) - 1.0)


def month_end(day) -> date:
    """The last calendar day of `day`'s month."""
    return (pd.Timestamp(day) + pd.offsets.MonthEnd(0)).date()


def complete(month_last_day: date, today: date) -> bool:
    """A month is over, and its return final, once its last day is past."""
    return month_last_day < today


def last_days_of_months(days: Iterable) -> pd.DatetimeIndex:
    """The last day of each month among `days`."""
    index = pd.DatetimeIndex(pd.to_datetime(list(days))).sort_values().unique()
    if index.empty:
        return index
    frame = pd.Series(index, index=index)
    return pd.DatetimeIndex(frame.groupby(index.to_period("M")).max().to_numpy())


def read_fred(conn, series: Sequence[str], table: str = FRED_LATEST) -> pd.DataFrame:
    """date x series of the current vintage of FRED series, NULLs dropped."""
    rows = conn.execute(
        f"SELECT series_id, date, value FROM {table} WHERE series_id = ANY(%s) AND value IS NOT NULL",
        (list(series),),
    ).fetchall()
    frame = pd.DataFrame(rows, columns=["series_id", "date", "value"])
    if frame.empty:
        return pd.DataFrame(columns=list(series))
    frame["date"] = pd.to_datetime(frame["date"])
    return frame.pivot(index="date", columns="series_id", values="value").sort_index()


def table_exists(conn, table: str) -> bool:
    return conn.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0] is not None


def missing_tables(conn, tables: Iterable[str]) -> Optional[str]:
    """The first of `tables` that does not exist, None if all do."""
    for table in tables:
        if not table_exists(conn, table):
            return table
    return None
