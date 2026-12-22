"""Every bitcoin option trade, from Deribit's public archive.

`history.deribit.com` serves the trades of about two years back, to anyone.
The days are read in order from the oldest it still serves, one file per day,
then one more day each day once it is over: catching up and keeping up are
the same loop, and stopping it at any point costs at most the day in hand.

**Holes are found by the exchange's own numbering.** `trade_seq` counts the
trades of each contract from 1 without a gap, so across the days too a
contract's next trade must follow the last one stored (`state.json` keeps the
last number of every contract still alive). Missing numbers are asked for by
number (`get_last_trades_by_instrument`). Those found are written to the day
they belong to; those the archive does not have are listed in the sidecar of
the day where the hole was seen. A contract seen for the first time at a
number above 1 traded before the archive starts, or has a hole: the same
request tells the two apart.

One request at a time, with a pause after each.
"""

from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import requests

from .files import (TRADES, day_file, day_start_ms, ms_day, next_day, parse_instrument, read_json, tree_bytes,
                    write_json, write_table)

logger = logging.getLogger("data_ingest.deribit")

REST_URL = "https://history.deribit.com/api/v2/public/"
PAGE = 10_000
DAY_MS = 86_400_000
FAR_FUTURE = 4_102_444_800_000  # 2100
#: A day is read this long after its end, for its last trades to have reached
#: the archive. One that comes later still is found by its number.
SETTLE = timedelta(hours=2)

SCHEMA = pa.schema([
    ("trade_id", pa.int64()),
    ("ts", pa.timestamp("ms", tz="UTC")),
    ("expiry", pa.date32()),
    ("strike", pa.int32()),
    ("is_call", pa.bool_()),
    ("trade_seq", pa.int32()),
    ("price", pa.float64()),
    ("amount", pa.float32()),
    ("is_buy", pa.bool_()),
    ("iv", pa.float32()),
    ("mark", pa.float64()),
    ("index", pa.float64()),
    ("liquidation", pa.string()),
    ("block_trade_id", pa.string()),
    ("combo_id", pa.string()),
    ("block_rfq_id", pa.int64()),
])
ENCODINGS = {"trade_id": "DELTA_BINARY_PACKED", "ts": "DELTA_BINARY_PACKED", "trade_seq": "DELTA_BINARY_PACKED",
             "iv": "BYTE_STREAM_SPLIT", "mark": "BYTE_STREAM_SPLIT", "index": "BYTE_STREAM_SPLIT",
             "block_rfq_id": "DELTA_BINARY_PACKED"}

Hole = Tuple[str, int, int]  # contract, first and last missing number


class Stopped(Exception):
    """The service is ending."""


class TooLarge(Exception):
    """The trades weigh more than they may."""


class Archive:
    """The two requests, spaced and tried again."""

    def __init__(self, currency: str = "BTC", pause: float = 1.0, attempts: int = 6,
                 session: Optional[requests.Session] = None, stop: Optional[threading.Event] = None):
        self.currency, self.pause, self.attempts = currency, pause, attempts
        self.session = session or requests.Session()
        self.stop = stop or threading.Event()

    def _get(self, method: str, params: dict) -> dict:
        for attempt in range(1, self.attempts + 1):
            if self.stop.is_set():
                raise Stopped()
            try:
                response = self.session.get(REST_URL + method, params=params, timeout=60)
                response.raise_for_status()
                result = response.json()["result"]
                self.stop.wait(self.pause)
                return result
            except (requests.RequestException, KeyError, ValueError) as exc:
                if attempt == self.attempts:
                    raise
                delay = self.pause * 5 * 2 ** (attempt - 1)
                logger.warning("Trades: %s, trying again in %.0f s", str(exc)[:200], delay)
                self.stop.wait(delay)
        raise AssertionError("unreachable")

    def start(self) -> int:
        """The time of the oldest trade the archive still serves."""
        trades = self._get("get_last_trades_by_currency_and_time", {
            "currency": self.currency, "kind": "option", "start_timestamp": 0,
            "end_timestamp": FAR_FUTURE, "count": 1, "sorting": "asc",
        })["trades"]
        if not trades:
            raise RuntimeError("The trade archive is empty")
        return trades[0]["timestamp"]

    def between(self, first_ms: int, last_ms: int) -> List[dict]:
        """Every trade of a time range, both ends included."""
        found: Dict[str, dict] = {}
        cursor = first_ms
        while True:
            page = self._get("get_last_trades_by_currency_and_time", {
                "currency": self.currency, "kind": "option", "start_timestamp": cursor,
                "end_timestamp": last_ms, "count": PAGE, "sorting": "asc",
            })
            before = len(found)
            found.update((t["trade_id"], t) for t in page["trades"])
            if not page["has_more"]:
                return list(found.values())
            if len(found) == before:
                raise RuntimeError(f"The trade archive does not advance past {cursor}")
            # The page may end in the middle of a millisecond: read it again.
            cursor = page["trades"][-1]["timestamp"]

    def numbered(self, contract: str, first: int, last: int) -> List[dict]:
        """The trades of one contract by number, as far as they exist."""
        found: Dict[int, dict] = {}
        while first <= last:
            page = self._get("get_last_trades_by_instrument", {
                "instrument_name": contract, "start_seq": first, "end_seq": last, "count": 1000, "sorting": "asc",
            })["trades"]
            new = {t["trade_seq"]: t for t in page if first <= t["trade_seq"] <= last}
            if not new:
                break
            found.update(new)
            first = max(new) + 1
        return list(found.values())


def trades_table(trades: Iterable[dict]) -> pa.Table:
    """The trades as rows, in the order of their ids. `amount` is in bitcoin
    (Deribit's `contracts` is the same number)."""
    columns: Dict[str, list] = {name: [] for name in SCHEMA.names}
    for t in sorted(trades, key=lambda t: int(t["trade_id"])):
        expiry, strike, is_call = parse_instrument(t["instrument_name"])
        row = (int(t["trade_id"]), t["timestamp"], expiry, strike, is_call, t["trade_seq"], t["price"], t["amount"],
               t["direction"] == "buy", t.get("iv"), t.get("mark_price"), t.get("index_price"),
               t.get("liquidation"), t.get("block_trade_id"), t.get("combo_id"), t.get("block_rfq_id"))
        for name, value in zip(SCHEMA.names, row):
            columns[name].append(value)
    return pa.table([pa.array(columns[f.name], f.type) for f in SCHEMA], schema=SCHEMA)


def find_holes(trades: Iterable[dict], last_seq: Dict[str, int]) -> List[Hole]:
    """The numbers missing between the last trade known of each contract
    (none: 0) and the last one of these trades."""
    numbers: Dict[str, List[int]] = {}
    for t in trades:
        numbers.setdefault(t["instrument_name"], []).append(t["trade_seq"])
    holes = []
    for contract, seqs in sorted(numbers.items()):
        previous = last_seq.get(contract, 0)
        for seq in sorted(seqs):
            if seq > previous + 1:
                holes.append((contract, previous + 1, seq - 1))
            previous = max(previous, seq)
    return holes


def ranges(contract: str, numbers: Iterable[int]) -> List[Hole]:
    out: List[Hole] = []
    for n in sorted(numbers):
        if out and out[-1][2] == n - 1:
            out[-1] = (contract, out[-1][1], n)
        else:
            out.append((contract, n, n))
    return out


class TradeStore:
    """The daily files, and how far they go."""

    def __init__(self, root: Path, currency: str = "BTC"):
        self.root, self.currency = root, currency

    @property
    def directory(self) -> Path:
        return self.root / TRADES / self.currency.lower()

    def state(self) -> dict:
        return read_json(self.directory / "state.json") or {}

    def save_state(self, state: dict) -> None:
        write_json(self.directory / "state.json", state)

    def write_day(self, day: date, table: pa.Table, **notes) -> None:
        path = day_file(self.root, TRADES, self.currency, day)
        write_table(path, table, ENCODINGS)
        self._describe(day, table, path.stat().st_size, notes)

    def write_lost_day(self, day: date) -> None:
        self._describe(day, SCHEMA.empty_table(), None, {"lost": True})

    def _describe(self, day: date, table: pa.Table, size: Optional[int], notes: dict) -> None:
        span = pc.min_max(table["ts"].cast(pa.int64())).as_py()
        write_json(day_file(self.root, TRADES, self.currency, day, ".json"), {
            "currency": self.currency, "day": day.isoformat(), "rows": table.num_rows, "bytes": size,
            "first_ts": span["min"], "last_ts": span["max"],
            "missing": [], "repaired": 0, "older": 0, "lost": False, **notes,
        })

    def add_late(self, day: date, trades: List[dict]) -> int:
        """Adds to a stored day the trades that were missing from it."""
        path = day_file(self.root, TRADES, self.currency, day)
        stored = pq.read_table(path, schema=SCHEMA) if path.exists() else SCHEMA.empty_table()
        late = trades_table(trades)
        late = late.filter(pc.invert(pc.is_in(late["trade_id"], value_set=stored["trade_id"].combine_chunks())))
        if late.num_rows:
            sidecar = read_json(day_file(self.root, TRADES, self.currency, day, ".json"))
            notes = {k: sidecar[k] for k in ("missing", "older", "lost")}
            self.write_day(day, pa.concat_tables([stored, late]).sort_by("trade_id"),
                           repaired=sidecar["repaired"] + late.num_rows, **notes)
        return late.num_rows


class TradeKeeper:
    """Reads the archive forward, one day at a time."""

    def __init__(self, store: TradeStore, archive: Archive, max_bytes: int = 0,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.store, self.archive, self.max_bytes, self.now = store, archive, max_bytes, now

    def last_complete_day(self) -> date:
        return (self.now() - SETTLE).date() - timedelta(days=1)

    def catch_up(self) -> int:
        """Stores every day over and not stored yet. Returns how many."""
        state = self.store.state()
        last = self.last_complete_day()
        if state and date.fromisoformat(state["next_day"]) > last:
            return 0
        oldest = self.archive.start()
        if state.get("archive_start") != oldest:
            logger.info("The trade archive starts at %s", datetime.fromtimestamp(oldest / 1000, tz=timezone.utc))
        state = {"next_day": ms_day(oldest).isoformat(), "last_seq": {}, "first_ts": oldest, **state,
                 "archive_start": oldest}
        stored = 0
        while (day := date.fromisoformat(state["next_day"])) <= last:
            if self.max_bytes and tree_bytes(self.store.directory) >= self.max_bytes:
                raise TooLarge(f"The trades weigh {self.max_bytes} bytes: stopped before {day}")
            self.read_day(day, state)
            self.store.save_state(state)
            stored += 1
        return stored

    def read_day(self, day: date, state: dict) -> None:
        start = day_start_ms(day)
        if state["archive_start"] >= start + DAY_MS:
            logger.error("Trades of %s: no longer in the archive", day)
            self.store.write_lost_day(day)
            state["next_day"] = next_day(day).isoformat()
            return
        trades = self.archive.between(start, start + DAY_MS - 1)
        if not trades:
            raise RuntimeError(f"Trades of {day}: the archive has none")

        if ms_day(state["first_ts"]) == day:
            # The archive opens here: each contract is counted from the first
            # number it shows, instead of asking what came before for each.
            for t in trades:
                before = t["trade_seq"] - 1
                state["last_seq"][t["instrument_name"]] = min(
                    state["last_seq"].get(t["instrument_name"], before), before)
        found, missing, older = self._look_for(find_holes(trades, state["last_seq"]), state)
        here = [t for t in found if start <= t["timestamp"] < start + DAY_MS]
        elsewhere: Dict[date, List[dict]] = {}
        for t in found:
            if not start <= t["timestamp"] < start + DAY_MS:
                elsewhere.setdefault(ms_day(t["timestamp"]), []).append(t)
        for other, late in sorted(elsewhere.items()):
            logger.warning("Trades of %s: %d late ones added", other, self.store.add_late(other, late))

        table = trades_table({t["trade_id"]: t for t in trades + here}.values())
        self.store.write_day(day, table, missing=missing, older=older, repaired=len(here))
        for t in trades:
            contract = t["instrument_name"]
            state["last_seq"][contract] = max(state["last_seq"].get(contract, 0), t["trade_seq"])
        state["last_seq"] = {c: n for c, n in state["last_seq"].items() if parse_instrument(c)[0] > day}
        state["next_day"] = next_day(day).isoformat()
        logger.info("Trades of %s: %d, %d recovered by number, %d numbers missing", day, table.num_rows,
                    len(found), sum(b - a + 1 for _, a, b in missing))

    def _look_for(self, holes: List[Hole], state: dict) -> Tuple[List[dict], List[Hole], int]:
        """What the archive has of the missing numbers, the ranges it does
        not have, and how many are only older than the archive's start."""
        found, missing, older = [], [], 0
        for contract, first, last in holes:
            got = [t for t in self.archive.numbered(contract, first, last) if t["timestamp"] >= state["first_ts"]]
            absent = set(range(first, last + 1)) - {t["trade_seq"] for t in got}
            if contract not in state["last_seq"]:
                # Never seen before: its numbers below the first one the
                # archive has were traded before the archive starts.
                begun = min((t["trade_seq"] for t in got), default=last + 1)
                old = {n for n in absent if n < begun}
                older += len(old)
                absent -= old
            found += got
            missing += ranges(contract, absent)
        return found, missing, older


class TradeRecorder:
    """Keeps the archive read, until stopped."""

    def __init__(self, keeper: TradeKeeper, every: float = 1800.0):
        self.keeper, self.every = keeper, every
        self.stop = keeper.archive.stop

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                self.keeper.catch_up()
            except Stopped:
                return
            except TooLarge as exc:
                logger.error("%s", exc)
            except Exception:
                logger.exception("Trades: not up to date, trying again in %.0f s", self.every)
            self.stop.wait(self.every)
