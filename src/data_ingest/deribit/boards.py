"""The whole bitcoin option board, every five minutes.

**One request for the board, sizes included.** The REST summary of all the
options has no size at the best prices, and asking each of the 960 contracts
for its ticker would be 960 requests. Subscribing to a ticker channel makes
Deribit send its current state at once: two subscriptions (500 channels each
at most) give the whole board in under a second. The connection is then
closed; nothing is kept open between two boards.

**A board belongs to a slot**, a multiple of five minutes since midnight UTC.
Each quote keeps the exchange's own time, `ts`, a second or two before or
after the slot on a normal board, later when it took several attempts.

**Nothing is skipped in silence.** A slot whose board could not be taken by
the end of `RETRY_FOR` is listed in the day's sidecar as missing, with the
last error; a slot nobody tried, because the recorder was not running, is
listed as such, and so is every slot of a day it did not run at all. A board
holding fewer contracts than were subscribed is kept, and listed as partial.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import websockets

from .files import (BOARDS, day_file, day_of, day_start_ms, ms_day, next_day, parse_instrument, read_json,
                    sidecars, write_json, write_table)

logger = logging.getLogger("data_ingest.deribit")

WS_URL = "wss://www.deribit.com/ws/api/v2"
SLOT_MS = 300_000
#: How long after its slot a board may still be taken. Later, it would say
#: more about the next one.
RETRY_FOR = 200.0
#: The most channels one subscription request takes.
CHANNELS = 500
NOT_RUNNING = "recorder not running"

SCHEMA = pa.schema([
    ("slot", pa.timestamp("ms", tz="UTC")),
    ("ts", pa.timestamp("ms", tz="UTC")),
    ("expiry", pa.date32()),
    ("strike", pa.int32()),
    ("is_call", pa.bool_()),
    ("bid", pa.float64()),
    ("bid_size", pa.float32()),
    ("ask", pa.float64()),
    ("ask_size", pa.float32()),
    ("mark", pa.float64()),
    ("mark_iv", pa.float32()),
    ("underlying", pa.float64()),
    ("index", pa.float64()),
    ("open_interest", pa.float32()),
])
ENCODINGS = {"ts": "DELTA_BINARY_PACKED", "slot": "DELTA_BINARY_PACKED"}
SORT = [("expiry", "ascending"), ("strike", "ascending"), ("is_call", "ascending"), ("slot", "ascending")]


def slot_of(ms: float) -> int:
    return int(ms) // SLOT_MS * SLOT_MS


def slot_name(slot: int) -> str:
    return datetime.fromtimestamp(slot / 1000, tz=timezone.utc).strftime("%H%M")


async def fetch_board(currency: str, timeout: float = 15.0) -> Tuple[int, List[dict]]:
    """The number of contracts subscribed to, and the ticker of each one
    that answered."""
    async with asyncio.timeout(60):
        async with websockets.connect(WS_URL, max_size=None, open_timeout=timeout) as ws:
            async def call(request_id: int, method: str, params: dict) -> None:
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}))

            await call(0, "public/get_instruments", {"currency": currency, "kind": "option", "expired": False})
            reply = json.loads(await asyncio.wait_for(ws.recv(), timeout))
            names = [i["instrument_name"] for i in _result(reply)]
            if not names:
                raise RuntimeError("Deribit lists no option")
            requests = [names[k:k + CHANNELS] for k in range(0, len(names), CHANNELS)]
            for request_id, part in enumerate(requests, start=1):
                await call(request_id, "public/subscribe", {"channels": [f"ticker.{n}.100ms" for n in part]})

            # A contract may trade while the others arrive: its first state is kept.
            subscribed, answered, tickers = 0, 0, {}
            deadline = time.monotonic() + timeout
            while answered < len(requests) or len(tickers) < subscribed:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                try:
                    message = json.loads(await asyncio.wait_for(ws.recv(), left))
                except asyncio.TimeoutError:
                    break
                if message.get("method") == "subscription":
                    ticker = message["params"]["data"]
                    tickers.setdefault(ticker["instrument_name"], ticker)
                else:
                    subscribed += len(_result(message))
                    answered += 1
            if not tickers:
                raise RuntimeError("no ticker received")
            return len(names), list(tickers.values())


def _result(reply: dict):
    if "result" not in reply:
        raise RuntimeError(f"Deribit answered {reply.get('error', reply)}")
    return reply["result"]


def board_table(slot: int, tickers: List[dict], listed: int) -> pa.Table:
    """The board as rows. A side without an order is NULL (Deribit sends a
    price of zero). A contract whose name is not understood is left out, so
    the board counts as partial."""
    columns: Dict[str, list] = {name: [] for name in SCHEMA.names}
    for t in tickers:
        try:
            expiry, strike, is_call = parse_instrument(t["instrument_name"])
        except ValueError as exc:
            logger.error("%s", exc)
            continue
        bid, ask = bool(t.get("best_bid_amount")), bool(t.get("best_ask_amount"))
        row = (slot, t["timestamp"], expiry, strike, is_call,
               t["best_bid_price"] if bid else None, t["best_bid_amount"] if bid else None,
               t["best_ask_price"] if ask else None, t["best_ask_amount"] if ask else None,
               t.get("mark_price"), t.get("mark_iv"), t.get("underlying_price"), t.get("index_price"),
               t.get("open_interest"))
        for name, value in zip(SCHEMA.names, row):
            columns[name].append(value)
    arrays = [pa.array(columns[f.name], f.type) for f in SCHEMA]
    return pa.table(arrays, schema=SCHEMA.with_metadata({"listed": str(listed)})).sort_by(SORT)


class BoardStore:
    """The files of the boards of one currency."""

    def __init__(self, root: Path, currency: str = "BTC"):
        self.root, self.currency = root, currency

    def open_dir(self, day: date) -> Path:
        target = day_file(self.root, BOARDS, self.currency, day)
        return target.parent / "open" / target.stem

    def part(self, slot: int) -> Path:
        return self.open_dir(ms_day(slot)) / f"{slot_name(slot)}.parquet"

    def has(self, slot: int) -> bool:
        return self.part(slot).exists() or day_file(self.root, BOARDS, self.currency, ms_day(slot)).exists()

    def add(self, slot: int, table: pa.Table) -> None:
        write_table(self.part(slot), table, ENCODINGS, level=9)

    def describe(self, day: date, until: int, failures: Optional[Dict[str, str]] = None,
                 closed: bool = False) -> dict:
        """Rewrites the sidecar of an open day from its boards on disk.
        `until` is the last slot that should be there; `failures` adds the
        errors of slots just given up on to those already noted."""
        path = day_file(self.root, BOARDS, self.currency, day, ".json")
        before = read_json(path) or {}
        errors = {**before.get("errors", {}), **(failures or {})}
        boards, partial, size = {}, [], 0
        for part in sorted(self.open_dir(day).glob("????.parquet")):
            meta = pq.read_metadata(part)
            listed = int(meta.metadata[b"listed"])
            boards[part.stem] = meta.num_rows
            size += part.stat().st_size
            if meta.num_rows < listed:
                partial.append([part.stem, meta.num_rows, listed])

        start = day_start_ms(day)
        first = before.get("from") or self._first_slot(day, boards)
        last = min(until, start + 86_400_000 - SLOT_MS)
        expected = [slot_name(s) for s in range(start, last + 1, SLOT_MS) if slot_name(s) >= first]
        sidecar = {
            "currency": self.currency, "day": day.isoformat(), "from": first,
            "expected": len(expected), "taken": len(boards), "last": max(boards, default=None),
            "missing": [[s, errors.get(s, NOT_RUNNING)] for s in expected if s not in boards],
            "partial": partial, "rows": sum(boards.values()), "bytes": size,
            "errors": {s: e for s, e in errors.items() if s not in boards}, "closed": closed,
        }
        write_json(path, sidecar)
        return sidecar

    def _first_slot(self, day: date, boards: dict) -> str:
        """Midnight, except on the very first day of the recording."""
        earlier = any(day_of(p) < day for p in sidecars(self.root, BOARDS, self.currency))
        return "0000" if earlier or not boards else min(boards)

    def close_days(self, today: date) -> List[date]:
        """Packs every open day before `today` into one file, and writes the
        sidecar of the days nothing was recorded at all."""
        closed = []
        known = [day_of(p) for p in sidecars(self.root, BOARDS, self.currency)]
        parts = [day_of(p) for p in self.open_dir(today).parent.glob("*") if p.is_dir()]
        first = min(known + parts, default=today)
        day = first
        while day < today:
            sidecar = read_json(day_file(self.root, BOARDS, self.currency, day, ".json"))
            if not (sidecar or {}).get("closed") or self.open_dir(day).exists():
                self._close(day)
                closed.append(day)
            day = next_day(day)
        return closed

    def _close(self, day: date) -> None:
        directory, target = self.open_dir(day), day_file(self.root, BOARDS, self.currency, day)
        parts = sorted(directory.glob("????.parquet"))
        if target.exists():
            # Stopped between the packed file and the removal of its parts.
            shutil.rmtree(directory, ignore_errors=True)
            sidecar = read_json(day_file(self.root, BOARDS, self.currency, day, ".json"))
        else:
            sidecar = self.describe(day, day_start_ms(next_day(day)) - SLOT_MS)
        if parts and not target.exists():
            table = pa.concat_tables([pq.read_table(p).replace_schema_metadata(None) for p in parts])
            write_table(target, table.sort_by(SORT), ENCODINGS)
            if pq.read_metadata(target).num_rows != sidecar["rows"]:
                raise RuntimeError(f"{target}: {sidecar['rows']} rows expected")
        sidecar.update(closed=True, bytes=target.stat().st_size if target.exists() else 0)
        write_json(day_file(self.root, BOARDS, self.currency, day, ".json"), sidecar)
        shutil.rmtree(directory, ignore_errors=True)
        logger.info("Boards of %s closed: %d of %d taken, %d bytes", day, sidecar["taken"],
                    sidecar["expected"], sidecar["bytes"])

    def make_room(self, max_bytes: int) -> List[date]:
        """Removes the oldest closed days while they weigh more than
        `max_bytes` (0: no limit). Their sidecars stay."""
        files = sorted((self.root / BOARDS / self.currency.lower()).glob("*.parquet"))
        total, removed = sum(p.stat().st_size for p in files), []
        for path in files:
            if max_bytes <= 0 or total <= max_bytes:
                break
            total -= path.stat().st_size
            path.unlink()
            removed.append(day_of(path))
            logger.warning("Removed the boards of %s: they weigh more than %d bytes", removed[-1], max_bytes)
        return removed


def quote_age_s(table: pa.Table, slot: int) -> float:
    """How far the median quote is from its slot, in seconds."""
    return (pc.quantile(table["ts"].cast(pa.int64()), 0.5)[0].as_py() - slot) / 1000


class BoardRecorder:
    """Takes the board of each slot and keeps the day's files."""

    def __init__(self, store: BoardStore, max_bytes: int = 0, fetch=fetch_board, clock=time.time,
                 sleep=asyncio.sleep):
        self.store, self.max_bytes = store, max_bytes
        self.fetch, self.clock, self.sleep = fetch, clock, sleep
        self.last_taken: Optional[int] = None

    async def take(self, slot: int) -> Optional[str]:
        """Takes one board, trying again until `RETRY_FOR` after its slot.
        Returns None, or the error it gave up on. An incomplete board is
        asked for once more, then the fuller of the two is kept: a contract
        that expires while the board is read will not come back."""
        best: Optional[pa.Table] = None
        error, pause, incomplete = None, 5.0, 0
        while True:
            try:
                listed, tickers = await self.fetch(self.store.currency)
                table = board_table(slot, tickers, listed)
                if table.num_rows and (best is None or table.num_rows > best.num_rows):
                    best = table
                if table.num_rows >= listed:
                    break
                error = f"{table.num_rows} contracts of {listed}"
                incomplete += 1
            except Exception as exc:  # whatever it is, the next attempt and the next slot must happen
                error = f"{type(exc).__name__}: {exc}"[:200]
            logger.warning("Board %s: %s", slot_name(slot), error)
            if incomplete > 1 or self.clock() + pause > slot / 1000 + RETRY_FOR:
                break
            await self.sleep(pause)
            pause *= 2
        if best is None:
            return error
        await asyncio.to_thread(self.store.add, slot, best)
        self.last_taken = slot
        logger.info("Board %s: %d contracts, median quote %+.1f s from its slot", slot_name(slot),
                    best.num_rows, quote_age_s(best, slot))
        return None

    async def step(self, slot: int) -> None:
        """One slot: its board, the day's sidecar, and the days now over."""
        error = None if self.store.has(slot) else await self.take(slot)
        failures = {slot_name(slot): error} if error else {}
        day = ms_day(slot)
        await asyncio.to_thread(self.store.describe, day, slot, failures)
        if await asyncio.to_thread(self.store.close_days, day):
            await asyncio.to_thread(self.store.make_room, self.max_bytes)

    async def run(self) -> None:
        # Restarted within a slot's time, as a deploy does: it is not lost.
        slot = slot_of(self.clock() * 1000)
        if self.clock() > slot / 1000 + RETRY_FOR:
            slot += SLOT_MS
        while True:
            await self.sleep(max(0.0, slot / 1000 - self.clock()))
            try:
                await self.step(slot)
            except Exception:
                logger.exception("Board %s not recorded", slot_name(slot))
            slot = max(slot + SLOT_MS, slot_of(self.clock() * 1000))


def last_board(root: Path, currency: str) -> Optional[datetime]:
    """The time of the last board the sidecars speak of."""
    for path in reversed(list(sidecars(root, BOARDS, currency))):
        sidecar = read_json(path)
        if sidecar.get("last"):
            time_of_day = timedelta(hours=int(sidecar["last"][:2]), minutes=int(sidecar["last"][2:]))
            return datetime.fromtimestamp(day_start_ms(day_of(path)) / 1000, tz=timezone.utc) + time_of_day
    return None
