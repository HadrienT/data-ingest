"""Daily end-of-day option chains of SPX, SPXW, XSP, SPY, QQQ, IWM and MSFT from
ThetaData, into `options.chain_history` (source `thetadata`), next to
Yahoo's `options.chain_snapshot` (#62).

**Origin.** A Theta Terminal (ThetaData's local gateway, v3 API) logged in
with the free account, asked for `/v3/option/history/eod` with every
expiration of one root on one session, as the backfill of #50 did. The
terminal runs as the compose service `theta-terminal`, on the stack's
internal network with no published port (docs/operations.md); the base URL
is `THETADATA_URL` (default `http://127.0.0.1:25503`, the compose services
get `http://theta-terminal:25503`).

**Why next to Yahoo's.** On the days both have (2026-10 to 2026-12-10), the
ETF chains are the same closing NBBO in both, but ThetaData's index chains
have 40-60 % more contracts, no crossed quote, three to four times tighter
put-call parity, and one file per session (Yahoo snapshots holidays with
later index quotes, #54). Yahoo's is kept; the consumer chooses.

**Method.** ThetaData builds its end-of-day report at 17:15 New York, and
the free account serves it with a day's delay: the run goes the next
morning (`schedule`, Tuesday to Saturday, New York time) and asks for every
NYSE session after the last one stored for `thetadata` (the backfill files
included, `chain-history-thetadata`), ticker by ticker, up to the last session
before today, and for those of the lookback that a ticker lacks; `--full`, from 2023-06-01, the
first day the free account serves (about 5,000 requests: hours, from the
command line, not from the DAG). One request per root and session, one
every 3.2 s (the free account allows 20 a minute, one at a time); the rows
are parsed by the backfill loader's parser and written one (ticker, session)
at a time, the SPX and SPXW roots of a session together (both are ^SPX).
A root added to `ROOTS` gets its history with `ingest run
options-chain-thetadata --since 2023-06-01`: only the (session, ticker) not
stored are asked for, some 900 requests, so about 50 minutes a root.
The load registry, `options.chain_history_loads`, gets the origin
`api:<root>/<day>`.

**Licence.** ThetaData's individual plans are for personal, non-business
use, without redistribution: the rows stay on this machine
(docs/sources.md, "Terms of use").

**What can be wrong.**
- A session the terminal has no data for (`472 No data found`), or that a
  root of a ticker lacks, is not written, and the run **fails** once the
  other sessions are written: the next run asks for it again. The last
  session is served the next day; a run started too early fails the same
  way, and Airflow's retries come back.
- The terminal logged out (`478 Invalid session ID`, another terminal took
  the login: never run two with the same account) or unreachable: retried
  five times, a minute apart at most, then the run fails.
- No open interest and no underlying price in this report.
- The free account's terms (history depth, delay, rate) can change without
  notice; a refusal is an error, not an empty day.
"""

from __future__ import annotations

import io
import logging
import os
import time
from datetime import date, datetime, timedelta
from typing import Dict, Iterator, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from psycopg import sql

from ..core.source import Window
from ._chain_history import LOADS_TABLE, ChainHistoryLoader, Unit, finish, nyse_sessions, parse_thetadata, ticker_of

logger = logging.getLogger("data_ingest.options_chain_thetadata")

#: The roots asked for, grouped by the ticker they are stored under.
ROOTS = ("SPXW", "SPX", "XSP", "SPY", "QQQ", "IWM", "MSFT")
#: The first session the free account serves.
FIRST = date(2023, 6, 1)
PACE_SECONDS = 3.2
#: HTTP statuses retried: 429 too many requests, 478 ThetaData's invalid
#: session (another terminal took the login), 5xx a server error.
TRANSIENT = {429, 478, 500, 502, 503, 504}
#: ThetaData's answer when it has nothing for the request.
NO_DATA = 472
ATTEMPTS = 5
TIMEOUT_SECONDS = 300
NEW_YORK = ZoneInfo("America/New_York")


def base_url() -> str:
    return (os.getenv("THETADATA_URL") or "http://127.0.0.1:25503").rstrip("/")


class MissingSessions(RuntimeError):
    """Sessions the run could not store, raised once the others are written."""


class OptionsChainThetaData(ChainHistoryLoader):
    name = "options-chain-thetadata"
    description = "Daily end-of-day option chains of SPX/SPXW/XSP/SPY/QQQ/IWM/MSFT from the Theta Terminal"
    history_source = "thetadata"
    # The morning after the session: the free account serves a session's
    # report the next day (docs/operations.md, "ThetaData").
    schedule = "30 6 * * 2-6"
    schedule_timezone = "America/New_York"
    lookback_days = 5

    def __init__(self, session: Optional[requests.Session] = None, pace: float = PACE_SECONDS) -> None:
        super().__init__()
        self._http = session or requests.Session()
        self._pace = pace
        self._next_at = 0.0

    def units(self) -> Iterator[Unit]:
        raise TypeError(f"{self.name} asks the terminal for the sessions it needs: run it through frames(db, window)")

    # ------------------------------------------------------------ sessions

    def registered(self, db) -> Set[Tuple[date, str]]:
        """The (session, ticker) stored, from the load registry."""
        with db.connect() as conn:
            if conn.execute("SELECT to_regclass(%s)", (f"{self.table.schema}.{LOADS_TABLE}",)).fetchone()[0] is None:
                return set()
            return {(day, ticker) for day, ticker in conn.execute(
                sql.SQL("SELECT date, ticker FROM {}.{} WHERE source = %s").format(
                    sql.Identifier(self.table.schema), sql.Identifier(LOADS_TABLE)), (self.history_source,))}

    def due(self, db, window: Window, today: Optional[date] = None) -> Dict[date, List[str]]:
        """The tickers to ask for, by session, up to the last session before
        today in New York: each one's sessions after its last stored, and those
        of the lookback it lacks. A run that failed between two tickers of a day
        leaves the others due. With `full`, everything from FIRST."""
        today = today or datetime.now(NEW_YORK).date()
        tickers = list(dict.fromkeys(ticker_of(root) for root in ROOTS))
        stored = set() if window.full else self.registered(db)
        lookback = window.start or today - timedelta(days=self.lookback_days)
        out: Dict[date, List[str]] = {}
        for ticker in tickers:
            days = [day for day, of in stored if of == ticker]
            first = FIRST if window.full else max(FIRST, min([lookback, *([max(days) + timedelta(days=1)] if days else [])]))
            for day in nyse_sessions(first, today - timedelta(days=1)):
                if (day, ticker) not in stored:
                    out.setdefault(day, []).append(ticker)
        return {day: out[day] for day in sorted(out)}

    # ---------------------------------------------------------------- HTTP

    def request(self, root: str, day: date) -> Optional[str]:
        """The CSV answer for one root and session, None when ThetaData has
        no data for it. Raises after ATTEMPTS transient failures."""
        url = f"{base_url()}/v3/option/history/eod"
        params = {"symbol": root, "expiration": "*", "start_date": day.strftime("%Y%m%d"),
                  "end_date": day.strftime("%Y%m%d"), "format": "csv"}
        for attempt in range(1, ATTEMPTS + 1):
            time.sleep(max(0.0, self._next_at - time.monotonic()))
            self._next_at = time.monotonic() + self._pace
            try:
                response = self._http.get(url, params=params, timeout=TIMEOUT_SECONDS)
            except requests.RequestException as exc:
                problem = f"unreachable ({exc})"
            else:
                if response.status_code == 200 and response.text.startswith("symbol,"):
                    return response.text
                if response.status_code == NO_DATA:
                    return None
                problem = f"HTTP {response.status_code}: {response.text[:200]}"
                if response.status_code not in TRANSIENT:
                    raise RuntimeError(f"{self.name}: {root} {day} refused, {problem}")
            logger.warning("%s: %s %s, attempt %d of %d: %s", self.name, root, day, attempt, ATTEMPTS, problem)
            if attempt < ATTEMPTS:
                time.sleep(min(15 * attempt, 60) * (self._pace / PACE_SECONDS))
        raise RuntimeError(f"{self.name}: {root} {day} failed {ATTEMPTS} times: {problem}")

    # -------------------------------------------------------------- frames

    def frames(self, db, window: Window) -> Iterator[pd.DataFrame]:
        due = self.due(db, window)
        days = list(due)
        logger.info("%s: %d session(s) to ask for%s", self.name, len(days),
                    f", {days[0]} to {days[-1]}" if days else "")
        groups: Dict[str, List[str]] = {}
        for root in ROOTS:
            groups.setdefault(ticker_of(root), []).append(root)
        missing: List[Tuple[date, str, List[str]]] = []
        for day in days:
            for ticker in due[day]:
                roots = groups[ticker]
                answers = {root: self.request(root, day) for root in roots}
                lacking = [root for root, text in answers.items() if text is None]
                if lacking:
                    missing.append((day, ticker, lacking))
                    logger.error("%s: no data for %s on %s (%s): not written", self.name, ticker, day,
                                 ", ".join(lacking))
                    continue
                frames = [parse_thetadata(io.StringIO(text), day) for text in answers.values()]
                origin = self.versioned("api:" + "+".join(f"{root}/{day}" for root in roots))
                frame = finish(pd.concat(frames, ignore_index=True), self.history_source, origin)
                if frame.empty:
                    missing.append((day, ticker, roots))
                    continue
                self._origin = origin
                yield frame
        self._origin = None
        if missing:
            raise MissingSessions(
                f"{self.name}: {len(missing)} (session, ticker) not stored: "
                + "; ".join(f"{d} {t} ({', '.join(r)})" for d, t, r in missing[:20]))
