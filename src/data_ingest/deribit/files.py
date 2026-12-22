"""Where the files are, how they are replaced, and the names of contracts.

    <root>/boards/btc/btc-2026-12-22.parquet             the boards of a day that is over
    <root>/boards/btc/btc-2026-12-22.json                its sidecar: what was taken, what is missing
    <root>/boards/btc/open/btc-2026-12-22/1905.parquet   one board of the day being recorded
    <root>/trades/btc/btc-2026-12-21.parquet             the trades of a day
    <root>/trades/btc/btc-2026-12-21.json                its sidecar
    <root>/trades/btc/state.json                         how far the archive was read

Every file is written whole beside its name, then renamed: a reader, or a
crash, sees the old one or the new one. Days are UTC.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Optional, Tuple

import pyarrow as pa
import pyarrow.parquet as pq

BOARDS = "boards"
TRADES = "trades"

_MONTHS = {m: i for i, m in enumerate(
    "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), start=1)}
_NAME = re.compile(r"([A-Z]+)-(\d{1,2})([A-Z]{3})(\d{2})-(\d+)-([CP])")


def parse_instrument(name: str) -> Tuple[date, int, bool]:
    """(expiry, strike, is_call) of `BTC-8JAN27-55000-P`. Raises ValueError
    on any other form."""
    match = _NAME.fullmatch(name)
    if match is None or match[3] not in _MONTHS:
        raise ValueError(f"Not an option name this recorder knows: {name!r}")
    return date(2000 + int(match[4]), _MONTHS[match[3]], int(match[2])), int(match[5]), match[6] == "C"


def day_file(root: Path, kind: str, currency: str, day: date, suffix: str = ".parquet") -> Path:
    base = currency.lower()
    return root / kind / base / f"{base}-{day.isoformat()}{suffix}"


def day_of(path: Path) -> date:
    return date.fromisoformat(path.name.split(".")[0][-10:])


def sidecars(root: Path, kind: str, currency: str) -> Iterator[Path]:
    """The sidecars of the recorded days, oldest first."""
    base = currency.lower()
    return iter(sorted((root / kind / base).glob(f"{base}-????-??-??.json")))


def day_start_ms(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000)


def ms_day(ms: int) -> date:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()


def next_day(day: date) -> date:
    return day + timedelta(days=1)


def _replace(path: Path, write) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    write(temporary)
    os.replace(temporary, path)


def write_json(path: Path, content: dict) -> None:
    _replace(path, lambda p: p.write_text(json.dumps(content, separators=(",", ":")) + "\n"))


def read_json(path: Path) -> Optional[dict]:
    return json.loads(path.read_text()) if path.exists() else None


def write_table(path: Path, table: pa.Table, encodings: dict, level: int = 19) -> None:
    """One row group, zstd, each column with the encoding measured to be the
    smallest for it (`encodings`), a dictionary for the others."""
    _replace(path, lambda p: pq.write_table(
        table, p, compression="zstd", compression_level=level, column_encoding=encodings or None,
        use_dictionary=[c for c in table.column_names if c not in encodings],
        row_group_size=max(table.num_rows, 1)))


def tree_bytes(directory: Path) -> int:
    return sum(p.stat().st_size for p in directory.rglob("*") if p.is_file())
