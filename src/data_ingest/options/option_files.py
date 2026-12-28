"""Reads the option history from its Parquet files (docs/option-parquet.md).

One file per table, source, ticker and month:

    <root>/chain_history_iv/optionsdx/^SPX/2021-07.parquet

A file's footer lists its sessions, each with its rows and the `loaded_at` of
the load registry, `options.<table>_loads`, which stays in Postgres. A reader
takes a session only if the footer says what the registry says: a missing file,
one left behind by a load, or a damaged one is an error, never a hole.

This module is the one reader of the files. It needs pyarrow and nothing else,
because quant-modeling (`api/app/option_files.py`) and quant-research
(`src/qresearch/option_files.py`) hold a copy of it, byte for byte. Change it in
data-ingest, then copy it.
"""

from __future__ import annotations

import json
import time
from datetime import date
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

TABLES = ("chain_history", "chain_history_iv")
#: The key of a row in both tables. A file is in the order of its last five
#: columns, preceded by the date; text in the order of its bytes.
KEY = ("source", "date", "ticker", "expiry", "root", "option_type", "strike")
FOOTER = b"data_ingest.copied_from"
#: Changed when a file written before must be written again. 2: every page has a
#: checksum. Without one, most flipped bits of a file read as other prices.
FORMAT = 2

#: One file: (table, source, ticker, month as YYYY-MM).
Part = Tuple[str, str, str, str]
#: What a file holds: per session (ISO date), [rows, loaded_at in microseconds].
Sessions = Dict[str, List[int]]
#: (date, row_count, loaded_at in whole microseconds) of each session.
Registry = Callable[[], Sequence[Tuple[date, int, int]]]

#: What a `Registry` runs, for (source, ticker, first, last), dates included.
REGISTRY_SQL = (
    "SELECT date, row_count, (extract(epoch FROM loaded_at) * 1000000)::bigint "
    "FROM options.{table}_loads WHERE source = %s AND ticker = %s AND date BETWEEN %s AND %s ORDER BY date"
)
#: A writer names a file a moment before it commits the registry: a reader that
#: finds them apart looks again this many times, this many seconds later.
ATTEMPTS, WAIT_SECONDS = 4, 0.5


class OptionFilesError(RuntimeError):
    """The files do not hold what the registry says."""


def path_of(root: Path, part: Part) -> Path:
    table, source, ticker, month = part
    for name in part:
        if not name or name.startswith(".") or "/" in name:
            raise ValueError(f"{name!r} cannot name a file")
    return Path(root) / table / source / ticker / f"{month}.parquet"


def said(metadata: pq.FileMetaData) -> Optional[dict]:
    """What a file's footer says of its content, None if it says nothing."""
    try:
        return json.loads((metadata.metadata or {})[FOOTER])
    except (KeyError, ValueError):
        return None


def read(root: Path, table: str, source: str, ticker: str, first: date, last: date, registry: Registry,
         columns: Optional[Sequence[str]] = None, where: Optional[pc.Expression] = None) -> Optional[pa.Table]:
    """The rows from `first` to `last`, both included, that `where` keeps, in
    the order of the files. None when the registry has no session there."""
    found = [rows for _, rows in months(root, table, source, ticker, first, last, registry, columns, where)]
    return pa.concat_tables(found) if found else None


def months(root: Path, table: str, source: str, ticker: str, first: date, last: date, registry: Registry,
           columns: Optional[Sequence[str]] = None, where: Optional[pc.Expression] = None,
           ) -> Iterator[Tuple[str, pa.Table]]:
    """`read`, a month at a time: what holds a long period in little memory."""
    wanted = _by_month(registry(), first, last)
    for month in sorted(wanted):
        part = (table, source, ticker, month)
        for attempt in range(1, ATTEMPTS + 1):
            try:
                rows = _read_month(path_of(root, part), wanted.get(month, {}), first, last, columns, where)
                break
            except OptionFilesError:
                if attempt == ATTEMPTS:
                    raise
                time.sleep(WAIT_SECONDS)
                wanted[month] = _by_month(registry(), first, last).get(month, {})
        yield month, rows


def _by_month(sessions: Sequence[Tuple[date, int, int]], first: date, last: date) -> Dict[str, Sessions]:
    out: Dict[str, Sessions] = {}
    for day, rows, loaded in sessions:
        if rows and first <= day <= last:
            out.setdefault(f"{day:%Y-%m}", {})[day.isoformat()] = [rows, loaded]
    return out


def _read_month(path: Path, wanted: Mapping[str, List[int]], first: date, last: date,
                columns: Optional[Sequence[str]], where: Optional[pc.Expression]) -> pa.Table:
    # One open file for the footer and the rows: a writer may replace it meanwhile.
    try:
        opened = pq.ParquetFile(path, page_checksum_verification=True)
    except FileNotFoundError:
        raise OptionFilesError(f"{path}: missing") from None
    except (OSError, pa.ArrowInvalid) as error:
        raise OptionFilesError(f"{path}: not readable ({error})") from error
    with opened as file:
        content = said(file.metadata)
        if content is None or content.get("format") != FORMAT:
            raise OptionFilesError(f"{path}: not a file of the option history")
        held = {day: counted for day, counted in content["sessions"].items()
                if counted[0] and first.isoformat() <= day <= last.isoformat()}
        if held != dict(wanted):
            apart = sorted(day for day in set(held) | set(wanted) if held.get(day) != wanted.get(day))
            raise OptionFilesError(f"{path}: not what the load registry says for {', '.join(apart[:5])}"
                                   + (f" and {len(apart) - 5} more" if len(apart) > 5 else ""))
        at = file.schema_arrow.get_field_index("date")
        groups = []
        for i in range(file.metadata.num_row_groups):
            stats = file.metadata.row_group(i).column(at).statistics
            if stats is None or not stats.has_min_max or (stats.min <= last and stats.max >= first):
                groups.append(i)
        names = file.schema_arrow.names
        try:
            rows = file.read_row_groups(groups, columns=_needed(names, columns, where))
        except (OSError, pa.ArrowInvalid) as error:
            raise OptionFilesError(f"{path}: not readable ({error})") from error
    inside = (pc.field("date") >= pa.scalar(first)) & (pc.field("date") <= pa.scalar(last))
    rows = rows.filter(inside)
    if rows.num_rows != sum(counted[0] for counted in wanted.values()):
        raise OptionFilesError(f"{path}: {rows.num_rows} rows from {first} to {last}, not what its footer says")
    if where is not None:
        rows = rows.filter(where)
    return rows if columns is None else rows.select(list(columns))


def _needed(names: Sequence[str], columns: Optional[Sequence[str]], where: Optional[pc.Expression]) -> List[str]:
    """The columns to read: those asked for, the date, and those `where` names."""
    if columns is None:
        return list(names)
    missing = [c for c in columns if c not in names]
    if missing:
        raise KeyError(f"no column {', '.join(missing)}")
    text = "" if where is None else str(where)
    return [c for c in names if c in columns or c == "date" or c in text]
