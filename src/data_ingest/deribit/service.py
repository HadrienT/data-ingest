"""The Deribit recorder: a service, like the order book capture.

    ingest deribit-record      boards every five minutes, trades every day

Two independent loops in one process, neither of which stops when the other
fails, and a health page saying whether each is up to date:

    GET /health/boards     200, or 503 when no board was taken for 15 minutes
    GET /health/trades     200, or 503 when the trades are late
    GET /health            both

The page is for Docker's healthcheck and quant-platform's probe, which raises
the alert (docs/deribit.md). It reads the files, not the loops' own idea of
how they are doing. Postgres is not needed: the recording goes on without it,
and `sources/deribit_files.py` describes the files there afterwards.
"""

from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Dict, Tuple

from ..core import health as health_page
from .boards import BoardRecorder, BoardStore, last_board
from .files import TRADES
from .trades import SETTLE, Archive, TradeKeeper, TradeRecorder, TradeStore

logger = logging.getLogger("data_ingest.deribit")

CURRENCY = "BTC"
#: Three boards missed in a row.
BOARDS_LATE = timedelta(minutes=15)
#: A finished day is stored within half an hour of `SETTLE`; twelve hours
#: leave room for an archive that is down for a while.
TRADES_LATE = timedelta(hours=12)
#: While the past is being read, a day takes seconds: an hour without one is
#: a download that stopped.
BACKFILL_LATE = timedelta(hours=1)


def boards_health(root: Path, now: datetime) -> Tuple[bool, str]:
    last = last_board(root, CURRENCY)
    if last is None:
        return False, "no board recorded"
    return now - last <= BOARDS_LATE, f"last board {last:%Y-%m-%d %H:%M} UTC"


def trades_health(root: Path, now: datetime) -> Tuple[bool, str]:
    store = TradeStore(root, CURRENCY)
    state = store.state()
    if not state:
        return False, "no trades stored"
    upcoming = date.fromisoformat(state["next_day"])
    text = f"trades stored up to {upcoming - timedelta(days=1)}"
    due = datetime(upcoming.year, upcoming.month, upcoming.day, tzinfo=timezone.utc) + timedelta(days=1) + SETTLE
    if now - due <= TRADES_LATE:
        return True, text
    written = (root / TRADES / CURRENCY.lower() / "state.json").stat().st_mtime
    idle = now - datetime.fromtimestamp(written, tz=timezone.utc)
    return idle <= BACKFILL_LATE, f"{text}, catching up, last day stored {idle.total_seconds() / 60:.0f} min ago"


def health(root: Path, now: datetime) -> Dict[str, Tuple[bool, str]]:
    return {"boards": boards_health(root, now), "trades": trades_health(root, now)}


def health_server(root: Path, port: int, host: str = "0.0.0.0") -> ThreadingHTTPServer:
    return health_page.health_server(("boards", "trades"), lambda now: health(root, now), port, host)


async def run(root: Path, boards_max_bytes: int, trades_max_bytes: int, port: int) -> None:
    server = health_server(root, port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    trades = TradeRecorder(TradeKeeper(TradeStore(root, CURRENCY), Archive(CURRENCY), trades_max_bytes))
    # A daemon thread: a request in flight does not delay the end of the service,
    # and a day half read is read again.
    threading.Thread(target=trades.run, daemon=True).start()
    logger.info("Recording Deribit's %s options into %s", CURRENCY, root)
    try:
        await BoardRecorder(BoardStore(root, CURRENCY), boards_max_bytes).run()
    finally:
        trades.stop.set()
        server.shutdown()
