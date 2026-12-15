"""Trading sessions of NYSE, Nasdaq, Cboe (index options) and CME (equity
index futures), in `refdata.exchange_sessions`, and how far each calendar
goes, in `refdata.calendar_coverage`.

One row per exchange and per day it is open: when the session opens and
closes, in UTC, and whether it closes early. **A day without a row is not a
trading day**, and a day outside `[first_day, last_day]` of the exchange's
coverage is not known either way: quant-trading reads both (its
`DataIngestCalendar`) and fails closed on the second.

Exchange names are quant-trading's (`Contract.exchange`): `NYSE`, `NASDAQ`,
`CBOE`, `CME`.

Origin: the `pandas_market_calendars` library (MIT licence), already a
dependency, whose calendars `NYSE`, `NASDAQ`, `CBOE_Index_Options` and
`CME_Equity` are the regular sessions: Cboe's index options 08:30-15:15
Chicago (no Global Trading Hours), CME's equity futures from 17:00 Chicago
the evening before to 16:00 (the `day` is the trading date, the open is on
the day before). Stored from 2000 to a year ahead.

What can be wrong:

- **A closure decided after the library's release** is not in it: a day of
  national mourning (NYSE closed on 9 January 2025) appears only once the
  library is upgraded, and until then the day ahead reads open. The calendar
  a year ahead is the rules, not an announcement.
- The library's CME hours: on 9 January 2025 it has CME closed, where CME's
  equity futures traded an abbreviated session. A day CME is open with an
  early close (Martin Luther King day, the Friday after Thanksgiving) is
  stored as an early close, its hours the library's.
- History before the hours changed (CME before 2012, Nasdaq's own history)
  is the library's reconstruction, not checked here.

Write mode: snapshot per exchange, so each run replaces an exchange's
calendar whole and a day the library no longer lists as open disappears. The
coverage is written in the same transaction.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Dict

import pandas as pd
import psycopg
from psycopg import sql

from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.exchange_calendars")

#: quant-trading's exchange name -> pandas_market_calendars' calendar.
CALENDARS: Dict[str, str] = {
    "NYSE": "NYSE",
    "NASDAQ": "NASDAQ",
    "CBOE": "CBOE_Index_Options",
    "CME": "CME_Equity",
}

FIRST_DAY = date(2000, 1, 1)
#: How far ahead the calendars go.
AHEAD = timedelta(days=365)

COVERAGE_TABLE = "calendar_coverage"


def sessions(exchange: str, first: date, last: date) -> pd.DataFrame:
    """The open days of `exchange` from `first` to `last`, as table rows."""
    import pandas_market_calendars as mcal

    calendar = mcal.get_calendar(CALENDARS[exchange])
    schedule = calendar.schedule(first.isoformat(), last.isoformat())
    early = set(calendar.early_closes(schedule).index)
    return pd.DataFrame({
        "exchange": exchange,
        "day": schedule.index.date,
        "open_at": schedule["market_open"].dt.tz_convert("UTC").to_numpy(),
        "close_at": schedule["market_close"].dt.tz_convert("UTC").to_numpy(),
        "early_close": [d in early for d in schedule.index],
    })


class ExchangeCalendars(Source):
    name = "exchange-calendars"
    description = "Trading sessions of NYSE, Nasdaq, Cboe and CME, 2000 to a year ahead (pandas_market_calendars)"
    write_mode = WriteMode.SNAPSHOT
    schedule = "30 5 * * 1"
    lookback_days = 0
    coverage = ()  # the calendar has its own coverage table

    table = TableSpec(
        schema="refdata",
        name="exchange_sessions",
        columns=(
            Column("exchange", "TEXT", nullable=False),
            Column("day", "DATE", nullable=False),
            Column("open_at", "TIMESTAMPTZ", nullable=False),
            Column("close_at", "TIMESTAMPTZ", nullable=False),
            Column("early_close", "BOOLEAN", nullable=False),
        ),
        primary_key=("exchange", "day"),
        snapshot_key=("exchange",),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        last = datetime.now(timezone.utc).date() + AHEAD
        frames = [sessions(exchange, FIRST_DAY, last) for exchange in CALENDARS]
        self._coverage = {exchange: (FIRST_DAY, last) for exchange in CALENDARS}
        frame = pd.concat(frames, ignore_index=True)
        bad = frame[frame["close_at"] <= frame["open_at"]]
        if not bad.empty:
            raise ValueError(f"{self.name}: sessions closing before they open: {bad.head().to_dict('records')}")
        return frame

    def _coverage_table(self) -> sql.Composed:
        return sql.SQL("{}.{}").format(sql.Identifier(self.table.schema), sql.Identifier(COVERAGE_TABLE))

    def ensure_companions(self, conn: psycopg.Connection) -> None:
        conn.execute(
            sql.SQL(
                "CREATE TABLE IF NOT EXISTS {} (\n"
                "    exchange TEXT PRIMARY KEY,\n"
                "    first_day DATE NOT NULL,\n"
                "    last_day DATE NOT NULL,\n"
                "    updated_at TIMESTAMPTZ NOT NULL\n"
                ")"
            ).format(self._coverage_table())
        )

    def after_write(self, cur: psycopg.Cursor, frame: pd.DataFrame) -> None:
        """The coverage of the exchanges just written, in their transaction:
        a reader never sees a coverage the sessions do not back."""
        for exchange in frame["exchange"].unique():
            first, last = self._coverage[exchange]
            cur.execute(
                sql.SQL(
                    "INSERT INTO {} (exchange, first_day, last_day, updated_at) VALUES (%s, %s, %s, now()) "
                    "ON CONFLICT (exchange) DO UPDATE SET first_day = EXCLUDED.first_day, "
                    "last_day = EXCLUDED.last_day, updated_at = EXCLUDED.updated_at"
                ).format(self._coverage_table()),
                (exchange, first, last),
            )
