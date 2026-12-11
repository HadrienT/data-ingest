"""Expiry dates of the US index derivatives, shared by `index-futures-daily`
and `final-settlements`.

Leading underscore so the registry's auto-discovery skips this module.

The monthly index options (SPX, and the quarterly index futures, which
settle on the same opening quotation) expire on the third Friday of the
month; when that Friday is an exchange holiday, on the trading day before.
It does happen: Good Friday was the third Friday of April 2025, Juneteenth
the third Friday of June 2026 (ESM26 and SPX expired on Thursday the 18th).
The trading days are NYSE's, from pandas-market-calendars: Cboe and CME's
equity index products close on the same holidays. The dated exchange
calendars of data-ingest#43 are where this belongs once they exist.
"""

from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache
from typing import List

import pandas_market_calendars as mcal


def third_friday(year: int, month: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(4 - first.weekday()) % 7 + 14)


@lru_cache(maxsize=None)
def _sessions(start: date, end: date) -> tuple:
    days = mcal.get_calendar("NYSE").valid_days(start.isoformat(), end.isoformat())
    return tuple(d.date() for d in days)


def nyse_sessions(start: date, end: date) -> List[date]:
    """NYSE trading days from `start` to `end`, both included."""
    return list(_sessions(start, end))


def monthly_expiry(year: int, month: int) -> date:
    """The last NYSE trading day on or before the month's third Friday."""
    friday = third_friday(year, month)
    return _sessions(friday - timedelta(days=7), friday)[-1]
