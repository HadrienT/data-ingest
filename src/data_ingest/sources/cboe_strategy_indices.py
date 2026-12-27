"""Closing levels of Cboe's option strategy indices: PUT and BXM.

The benchmarks of quant-backtest's option strategies (B18): **PUT**, the
PutWrite index (sells at-the-money SPX puts every month against Treasury
bills), and **BXM**, the BuyWrite index (holds the S&P 500 with its dividends
and sells a one-month at-the-money SPX call). `prices.cboe_strategy_indices`,
one row per index and day.

**Origin.** Cboe's own index histories, the CSV behind its index pages (see
`_cboe`), the address in `source`. Cboe's website terms apply: free to read,
not to redistribute, so the values stay on this machine (docs/sources.md,
"Terms of use").

**From when.** Cboe's free files are daily from 2002-03-22 for BXM and from
2007-01-03 for PUT (read on 2026-12-27), although the indices are computed back
to 1986-1988. PUT's file also has seven isolated levels between 1991 and 2004:
they are not stored, since a return between two of them would read as a day's.

**Read as published.** `close` is Cboe's figure, NUMERIC, never rounded. Both
are total return indices: do not add dividends or interest. A row for a day
that is not an NYSE session is not stored, one given twice with two values
neither, and a level that moves by more than MAX_MOVE between two rows is
kept and logged: it is a level to look at, not one to correct.

The file is the whole history each time (a few hundred kilobytes): a routine
run writes its last days, `--full` all of it.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Callable
from zoneinfo import ZoneInfo

import pandas as pd

from ._cboe import CBOE_URL, Series, parse_history
from ._expiries import nyse_sessions
from ._intl_providers import _get
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.cboe_strategy_indices")

#: index -> the first day of its daily history in Cboe's file.
INDICES = {"PUT": date(2007, 1, 3), "BXM": date(2002, 3, 22)}
#: The S&P 500's worst day, 1987-10-19, was -20.5 %, and a written option
#: gains no more than its premium.
MAX_MOVE = Decimal("0.21")
NEW_YORK = ZoneInfo("America/New_York")


def sessions_only(index: str, series: Series) -> Series:
    """The values of the NYSE sessions of the daily history, in order of date."""
    series = {day: value for day, value in series.items() if day >= INDICES[index]}
    if not series:
        raise ValueError(f"Cboe's history of {index} has no readable value: its format has changed")
    sessions = set(nyse_sessions(min(series), max(series)))
    kept = {day: series[day] for day in sorted(series) if day in sessions}
    if len(kept) < len(series):
        logger.info("%s: %d rows on days without a session, not stored", index, len(series) - len(kept))
    if len(kept) < len(sessions):
        logger.warning("%s: %d sessions from %s have no value", index, len(sessions) - len(kept), min(series))
    days = list(kept)
    for before, day in zip(days, days[1:]):
        if abs(kept[day] / kept[before] - 1) > MAX_MOVE:
            logger.error("%s goes from %s on %s to %s on %s", index, kept[before], before, kept[day], day)
    return kept


class CboeStrategyIndices(Source):
    name = "cboe-strategy-indices"
    description = "Daily closing levels of Cboe's PutWrite (PUT) and BuyWrite (BXM) indices"
    write_mode = WriteMode.UPSERT
    # After final-settlements, which reads the same site; a level the file
    # does not have yet is written by the next runs.
    schedule = "35 22 * * 1-5"
    lookback_days = 10
    catch_up_on = "date"

    table = TableSpec(
        schema="prices",
        name="cboe_strategy_indices",
        columns=(
            Column("index_id", "TEXT", nullable=False),
            Column("date", "DATE", nullable=False),
            Column("close", "NUMERIC", nullable=False),
            Column("source", "TEXT", nullable=False),
        ),
        primary_key=("index_id", "date"),
        indexes=(("date",),),
    )

    def __init__(self, get: Callable[[str], str] = _get) -> None:
        self._get = get

    def fetch(self, window: Window) -> pd.DataFrame:
        today = datetime.now(NEW_YORK).date()
        rows = []
        for index in INDICES:
            url = CBOE_URL.format(symbol=index)
            for day, close in sessions_only(index, parse_history(self._get(url))).items():
                inside = window.full or window.start is None or day >= window.start
                if inside and day <= min(window.end or today, today):
                    rows.append((index, day, close, url))
        return pd.DataFrame(rows, columns=self.table.column_names)
