"""Where the option history lives: `options.chain_history` and
`options.chain_history_iv`, in Postgres, in Parquet files, or in both
(docs/option-parquet.md).

`OPTION_STORE` says it, and is meant to move one step at a time:

| value | written | read |
|---|---|---|
| `postgres` (default) | tables | tables |
| `both` | tables and files | tables |
| `files-first` | tables and files | files |
| `files` | files | files |

Every step up to `files-first` is undone by setting the previous one. Under
`files` the tables age: they miss what is loaded and keep the old rows of what is
loaded again. Going back takes `ingest parquet-copy restore` too
(docs/option-parquet.md, "Going back"). The registries (`chain_history_loads`,
`chain_history_iv_loads`), the expiries and the dividends stay in Postgres at
every step.

**A write** holds the lock of every file it touches, changes Postgres, prepares
the files under temporary names, checks them, gives them their names and then
commits. A failure before the names leaves both sides as they were. Between the
names and the commit, a crash leaves files ahead of the registry: readers refuse
them, and the load or computation is due again.
"""

from __future__ import annotations

import enum
import fcntl
import hashlib
import json
import os
import shutil
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple

import pandas as pd
import psycopg
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from ..core.spec import TableSpec
from . import option_files
from .option_files import FOOTER, FORMAT, KEY, Part, Sessions, path_of

#: Rows of a row group: what a reader of one session skips the others by.
ROW_GROUP = 131_072

_ARROW = {
    "TEXT": pa.string(), "DATE": pa.date32(), "DOUBLE PRECISION": pa.float64(), "INTEGER": pa.int32(),
    "BIGINT": pa.int64(), "TIMESTAMPTZ": pa.timestamp("us", "UTC"),
}


class Mismatch(Exception):
    """A file, or the rows for one, are not what they should be."""


class NoRoom(RuntimeError):
    """Too little free disk to write a file."""


# ------------------------------------------------------------------ settings


class Store(str, enum.Enum):
    POSTGRES = "postgres"
    BOTH = "both"
    FILES_FIRST = "files-first"
    FILES = "files"

    @property
    def writes_tables(self) -> bool:
        return self is not Store.FILES

    @property
    def writes_files(self) -> bool:
        return self is not Store.POSTGRES

    @property
    def reads_files(self) -> bool:
        return self in (Store.FILES_FIRST, Store.FILES)


def store() -> Store:
    """The setting, read at each use: the processes of a recompute inherit it."""
    value = os.getenv("OPTION_STORE") or Store.POSTGRES.value
    try:
        return Store(value)
    except ValueError:
        raise ValueError(f"OPTION_STORE={value!r}: one of {', '.join(s.value for s in Store)}") from None


def root() -> Path:
    return Path(os.getenv("PARQUET_DIR") or "data/parquet")


def min_free_gb() -> float:
    return float(os.getenv("PARQUET_MIN_FREE_GB") or 5)


# -------------------------------------------------------------------- reading


def registry(conn: psycopg.Connection, table: str, source: str, ticker: str, first: date, last: date,
             schema: str = "options") -> option_files.Registry:
    query = option_files.REGISTRY_SQL.format(table=table).replace("options.", f'"{schema}".', 1)
    return lambda: conn.execute(query, (source, ticker, first, last)).fetchall()


def files(conn: psycopg.Connection, table: str, source: str, ticker: str, first: date, last: date,
          columns: Optional[Sequence[str]] = None, where: Optional[pc.Expression] = None,
          schema: str = "options") -> Optional[pa.Table]:
    """The rows of the files, None when the registry has no session there."""
    return option_files.read(root(), table, source, ticker, first, last,
                             registry(conn, table, source, ticker, first, last, schema), columns, where)


def rows(conn: psycopg.Connection, table: str, source: str, ticker: str, first: date, last: date,
         columns: Sequence[str], where: Optional[pc.Expression] = None, schema: str = "options") -> pd.DataFrame:
    """The rows from `first` to `last` that `where` keeps, from wherever the
    setting reads: the same values, in the same order. For scripts and checks;
    what runs every day asks Postgres for less."""
    if store().reads_files:
        found = files(conn, table, source, ticker, first, last, columns, where, schema)
        return pd.DataFrame(columns=list(columns)) if found is None else found.to_pandas()
    from .parquet_copy import fetch, schema_of

    found = fetch(conn, table, schema_of(conn, table, schema), source, ticker, first, last, schema)
    return (found if where is None else found.filter(where)).select(list(columns)).to_pandas()


def require_tables(conn: psycopg.Connection, table: str, registry_table: str, schema: str = "options") -> None:
    """Where the setting uses the tables, refuses to go on without the one whose
    registry has rows: it was dropped, and the setting was lost. An empty table
    in its place would read as a history that never was."""
    if store() is Store.FILES:
        return
    there = [conn.execute("SELECT to_regclass(%s)", (f'"{schema}"."{name}"',)).fetchone()[0] is not None
             for name in (table, registry_table)]
    if there == [False, True] and conn.execute(
            f'SELECT EXISTS (SELECT 1 FROM "{schema}"."{registry_table}")').fetchone()[0]:
        raise Mismatch(f"{schema}.{table} is gone and {registry_table} is not empty: set OPTION_STORE=files "
                       f"(it is {store().value})")


def ahead(conn: psycopg.Connection, table: str, sources: Iterable[str], first: date, last: date,
          schema: str = "options") -> set:
    """The (source, ticker, date) that the files and the registry do not give
    alike, between two dates: what a crash between the names and the commit left."""
    known: Dict[Part, Sessions] = {}
    for source, ticker, day, count, loaded in conn.execute(
            f"SELECT source, ticker, date, row_count, (extract(epoch FROM loaded_at) * 1000000)::bigint "
            f'FROM "{schema}"."{table}_loads" WHERE source = ANY(%s) AND date BETWEEN %s AND %s',
            (list(sources), first, last)):
        known.setdefault((table, source, ticker, f"{day:%Y-%m}"), {})[day.isoformat()] = [count, loaded]
    out = set()
    for part, sessions in known.items():
        path = path_of(root(), part)
        held = ((footer(path) if path.exists() else None) or {}).get("sessions", {})
        out |= {(part[1], part[2], date.fromisoformat(day)) for day, counted in sessions.items()
                if counted[0] and held.get(day) != counted}
    return out


# ------------------------------------------------------------------ the rows


def arrow_schema(spec: TableSpec) -> pa.Schema:
    return pa.schema([(c.name, _ARROW[c.type]) for c in spec.columns])


def to_arrow(spec: TableSpec, frame: pd.DataFrame) -> pa.Table:
    """The frame as the table would store it: its types, a NaN as a NULL where
    the column takes one, sorted by contract, and no contract twice."""
    columns = []
    for column in spec.columns:
        values, kind = frame[column.name], _ARROW[column.type]
        if pa.types.is_floating(kind):
            array = pa.array(values.to_numpy(dtype=float, na_value=float("nan")), kind, from_pandas=column.nullable)
        elif pa.types.is_integer(kind):
            array = pa.array(values.astype("Int64"), kind)
        elif pa.types.is_timestamp(kind):
            array = pa.array(pd.to_datetime(values, utc=True).dt.as_unit("us"), kind)
        else:
            array = pa.array(values.astype(object), kind, from_pandas=True)
        if isinstance(array, pa.ChunkedArray):
            array = array.combine_chunks()
        if array.null_count and not column.nullable:
            raise ValueError(f"{spec.qualified}: {column.name} is missing in {array.null_count} rows")
        columns.append(array)
    table = pa.Table.from_arrays(columns, schema=arrow_schema(spec))
    table = table.take(pc.sort_indices(table, [(k, "ascending") for k in ORDER]))
    check_keys(table, spec.qualified)
    return table


#: The order of the rows in a file: text by its bytes, as Postgres's "C" collation.
ORDER = ("source", "ticker", "date", "expiry", "root", "option_type", "strike")


def check_keys(rows_: pa.Table, name: str) -> None:
    keys = rows_.select(KEY)
    if any(keys[c].null_count for c in KEY):
        raise Mismatch(f"{name}: a NULL in the key")
    distinct = keys.group_by(list(KEY)).aggregate([]).num_rows
    if distinct != rows_.num_rows:
        raise Mismatch(f"{name}: {rows_.num_rows - distinct} duplicate rows")


def checksum(rows_: pa.Table, columns: Iterable[str]) -> str:
    """Of the values, in their order: equal for equal rows, on any machine. It
    is not the md5 of Postgres's text of the rows, hence its prefix."""
    digest = hashlib.md5()
    for name in columns:
        values = rows_[name].combine_chunks()
        digest.update(f"{name}:{len(values)}:".encode())
        digest.update(pc.is_null(values).to_numpy(zero_copy_only=False).tobytes())
        if pa.types.is_string(values.type):
            digest.update(json.dumps(values.to_pylist()).encode())
        else:
            if pa.types.is_date32(values.type):
                values = values.cast(pa.int32())
            values = values.fill_null(0).to_numpy(zero_copy_only=False)
            digest.update(values.astype(values.dtype.newbyteorder("<")).tobytes())
    return f"values:{digest.hexdigest()}"


# ----------------------------------------------------------------- the files


def footer(path: Path) -> Optional[dict]:
    """What a file says it holds, None if it is not a readable file of the history."""
    try:
        return option_files.said(pq.read_metadata(path))
    except (OSError, pa.ArrowInvalid):
        return None


def read_file(path: Path) -> pa.Table:
    """The whole file, every page against its checksum."""
    with pq.ParquetFile(path, page_checksum_verification=True) as file:
        return file.read().replace_schema_metadata(None)


def same(sent: pa.Table, stored: pa.Table) -> bool:
    """Every value identical, a NaN being equal to a NaN, a NULL only to a NULL."""
    if sent.num_rows != stored.num_rows or set(sent.column_names) != set(stored.column_names):
        return False
    for name in sent.column_names:
        a, b = sent[name], stored[name]
        if a.type != b.type:
            return False
        if pa.types.is_floating(a.type):
            nan_a, nan_b = pc.is_nan(a), pc.is_nan(b)
            if not nan_a.equals(nan_b):
                return False
            a, b = pc.if_else(nan_a, 0.0, a), pc.if_else(nan_b, 0.0, b)
        if not a.equals(b):
            return False
    return True


@contextmanager
def locked(folder: Path, parts: Iterable[Part], wait: bool = True) -> Iterator[None]:
    """Holds the files of `parts` against every other writer. Taken before any
    lock of Postgres and in one order, so that two writers cannot wait for each
    other; released after the commit, so that none starts from what is about to
    change. The kernel releases it if the process dies."""
    held = []
    try:
        (folder / ".locks").mkdir(parents=True, exist_ok=True)
        for part in sorted(set(parts)):
            path_of(folder, part)  # refuses a name that is not one
            held.append(open(folder / ".locks" / "~".join(part), "w"))
            fcntl.flock(held[-1], fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield
    finally:
        for lock in held:
            lock.close()


def let_read(path: Path) -> None:
    """Lets every user of the machine read a file or enter a folder, whatever
    the umask of its writer: the consumers' containers run as another one
    (quant-modeling's API). Only its owner can."""
    mode = path.stat().st_mode & 0o7777
    wanted = mode | (0o555 if path.is_dir() else 0o444)
    if mode != wanted:
        path.chmod(wanted)


def _partial(path: Path) -> Path:
    return path.with_suffix(".partial")


def prepare(folder: Path, part: Part, content: pa.Table, sessions: Sessions) -> Path:
    """Writes the file under a temporary name and reads it back. The caller
    holds its lock."""
    path = path_of(folder, part)
    path.parent.mkdir(parents=True, exist_ok=True)
    for made in (folder, *(folder.joinpath(*part[:n]) for n in (1, 2, 3))):
        let_read(made)
    partial = _partial(path)
    text = {"format": FORMAT, "sessions": dict(sorted(sessions.items())),
            "copied_at": datetime.now().astimezone().isoformat(timespec="seconds")}
    try:
        with pq.ParquetWriter(partial, content.schema, compression="zstd", compression_level=3,
                              write_page_checksum=True) as writer:
            writer.write_table(content, row_group_size=ROW_GROUP)
            writer.add_key_value_metadata({FOOTER: json.dumps(text).encode()})
        let_read(partial)
        with open(partial, "rb") as f:
            os.fsync(f.fileno())
        if footer(partial) != text or not same(content, read_file(partial)):
            raise Mismatch(f"{'/'.join(part)}: the file does not read back as written")
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return partial


def publish(path: Path) -> None:
    """Gives a prepared file its name, for good."""
    os.replace(_partial(path), path)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


#: What a session becomes: its rows and the registry's `loaded_at` in
#: microseconds, or None when it is no longer stored.
Change = Optional[Tuple[pa.Table, int]]


def replace_sessions(table: str, source: str, changes: Mapping[Tuple[str, date], Change],
                     folder: Optional[Path] = None) -> None:
    """Replaces whole sessions (ticker, date) in their files and leaves the
    others as they are. Every file is ready before the first gets its name. The
    caller holds the locks (`parts_of`) and commits the registry next."""
    folder = folder or root()
    by_part: Dict[Part, Dict[str, Change]] = {}
    for (ticker, day), change in changes.items():
        by_part.setdefault((table, source, ticker, f"{day:%Y-%m}"), {})[day.isoformat()] = change
    free = shutil.disk_usage(folder).free / 1e9
    if free < min_free_gb():
        raise NoRoom(f"{free:.1f} GB of disk free, under PARQUET_MIN_FREE_GB = {min_free_gb():g}")
    ready: List[Path] = []
    gone: List[Path] = []
    try:
        for part, days in sorted(by_part.items()):
            path = path_of(folder, part)
            content, sessions = _merged(path, part, days)
            if content is None:
                gone.append(path)
            else:
                prepare(folder, part, content, sessions)
                ready.append(path)
        for path in list(ready):
            publish(path)
            ready.remove(path)
        for path in gone:
            path.unlink(missing_ok=True)
    finally:
        for path in ready:
            _partial(path).unlink(missing_ok=True)


def parts_of(table: str, source: str, sessions: Iterable[Tuple[str, date]]) -> List[Part]:
    return sorted({(table, source, ticker, f"{day:%Y-%m}") for ticker, day in sessions})


def _merged(path: Path, part: Part, days: Mapping[str, Change]) -> Tuple[Optional[pa.Table], Sessions]:
    """(the file's rows once `days` are replaced, None if none is left; its sessions)."""
    name = "/".join(part)
    sessions: Sessions = {}
    kept: Optional[pa.Table] = None
    if path.exists():
        text = footer(path)
        if text is None or text.get("format") != FORMAT:
            raise Mismatch(f"{name}: the file in place is not readable or of an older format, nothing is written over "
                           "it; while Postgres has the rows, `ingest parquet-copy copy` writes it again")
        sessions = {day: counted for day, counted in text["sessions"].items() if day not in days}
        if sessions:
            kept = read_file(path)
            replaced = pa.array([date.fromisoformat(day) for day in days], pa.date32())
            kept = kept.filter(pc.invert(pc.is_in(kept["date"], replaced)))
            if kept.num_rows != sum(counted[0] for counted in sessions.values()):
                raise Mismatch(f"{name}: the file in place has not the rows its footer says")
    new = []
    for day, change in days.items():
        if change is None:
            continue
        rows_, loaded = change
        _check_place(rows_, part, day)
        sessions[day] = [rows_.num_rows, loaded]
        new.append(rows_)
    if not sessions:
        return None, {}
    if kept is not None and new:
        kept = _in_shape(kept, new[0].schema)
    content = pa.concat_tables([t for t in (kept, *new) if t is not None])
    content = content.take(pc.sort_indices(content, [(k, "ascending") for k in ORDER]))
    check_keys(content, name)
    return content, sessions


def _check_place(rows_: pa.Table, part: Part, day: str) -> None:
    _, source, ticker, _ = part
    for name, value in (("source", source), ("ticker", ticker), ("date", date.fromisoformat(day))):
        if rows_.num_rows and pc.unique(rows_[name]).to_pylist() != [value]:
            raise Mismatch(f"{'/'.join(part)} {day}: rows of another {name}")


def _in_shape(rows_: pa.Table, schema: pa.Schema) -> pa.Table:
    """Rows written before a column was added have no value for it."""
    lost = set(rows_.column_names) - set(schema.names)
    if lost:
        raise Mismatch(f"the file has columns the table no longer has: {', '.join(sorted(lost))}")
    return pa.table([rows_[f.name] if f.name in rows_.column_names else pa.nulls(rows_.num_rows, f.type)
                     for f in schema], schema=schema)
