"""A Parquet copy of the option history, beside Postgres, which stays the
reference: `options.chain_history` and `options.chain_history_iv`.

One file per table, source, ticker and month:

    <root>/chain_history_iv/optionsdx/^SPX/2021-07.parquet

A file's footer says what it was copied from: for each session, the rows and
the `loaded_at` of the table's load registry (`<table>_loads`). A file is up
to date when that is what the registry says now, so one command, `copy`, makes
the copy, resumes one that was stopped, adds the last sessions and takes in a
recompute: it rewrites the months that differ and no other.

A month is read in one read-only transaction, registry and rows together. It is
written under a temporary name, read back, compared with the rows Postgres sent
value by value, checked for duplicates and against the registry's counts, and
only then given its name: a reader sees the old file or the new one.

The copy may one day outlive the tables, so nothing in Postgres makes it lose a
session by itself: a session or a month gone from the registry is reported, the
file is left alone, and the command fails. `--prune` accepts the loss.

Needs psycopg and pyarrow only, and runs as a script too:

    python parquet_copy.py copy|verify|status ROOT [--table NAME] ...
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import shutil
import signal
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

import psycopg
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pcsv
import pyarrow.parquet as pq
from psycopg import sql

logger = logging.getLogger("data_ingest.parquet_copy")

SCHEMA = "options"
TABLES = ("chain_history", "chain_history_iv")
#: The primary key of both tables, whatever the order of its index.
KEY = ("source", "date", "ticker", "expiry", "root", "option_type", "strike")
#: Changed when a file written before must be written again.
FORMAT = 1
FOOTER = b"data_ingest.copied_from"
#: Rows of a row group: what a reader of one session skips the others by.
ROW_GROUP = 131_072

_ARROW = {
    "text": pa.string(), "date": pa.date32(), "double precision": pa.float64(), "integer": pa.int32(),
    "bigint": pa.int64(), "timestamp with time zone": pa.timestamp("us", "UTC"),
}

#: One file: (table, source, ticker, month as YYYY-MM).
Part = Tuple[str, str, str, str]
#: What a file holds: per session (ISO date), [rows, loaded_at in microseconds].
Sessions = Dict[str, List[int]]


class Stop(Exception):
    """The copy must not go on: disk or memory short, or asked to stop."""


class Mismatch(Exception):
    """A file or the rows sent are not what the registry says."""


@dataclass
class Report:
    written: int = 0
    current: int = 0
    rows: int = 0
    bytes: int = 0
    sessions: int = 0
    problems: List[str] = field(default_factory=list)

    def problem(self, text: str) -> None:
        logger.error(text)
        self.problems.append(text)


def path_of(root: Path, part: Part) -> Path:
    table, source, ticker, month = part
    for name in part:
        if not name or name.startswith(".") or "/" in name:
            raise ValueError(f"{name!r} cannot name a file")
    return root / table / source / ticker / f"{month}.parquet"


def connect(conninfo: str = "") -> psycopg.Connection:
    """A connection that cannot write, and leaves the machine to the others."""
    conn = psycopg.connect(conninfo, options=(
        "-c default_transaction_read_only=on -c default_transaction_isolation=repeatable\\ read "
        "-c max_parallel_workers_per_gather=0 -c statement_timeout=1800000 "
        "-c timezone=UTC -c datestyle=ISO -c extra_float_digits=1"))
    if conn.execute("SHOW transaction_read_only").fetchone()[0] != "on":
        raise RuntimeError("the session is not read-only")
    conn.rollback()
    return conn


# ------------------------------------------------------------------ Postgres


def registry(conn: psycopg.Connection, table: str, source: Optional[str] = None,
             month: Optional[str] = None) -> Dict[Part, Sessions]:
    """What the table's load registry holds, by file."""
    where, values = [], []
    if source is not None:
        where.append("source = %s")
        values.append(source)
    if month is not None:
        first = date.fromisoformat(f"{month}-01")
        where.append("date >= %s AND date < (%s::date + interval '1 month')")
        values += [first, first]
    parts: Dict[Part, Sessions] = {}
    for src, ticker, day, rows, loaded in conn.execute(
        sql.SQL("SELECT source, ticker, date, row_count, (extract(epoch FROM loaded_at) * 1000000)::bigint "
                "FROM {}.{}" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY date").format(
            sql.Identifier(SCHEMA), sql.Identifier(f"{table}_loads")), values,
    ):
        parts.setdefault((table, src, ticker, f"{day:%Y-%m}"), {})[day.isoformat()] = [rows, loaded]
    return parts


def schema_of(conn: psycopg.Connection, table: str) -> pa.Schema:
    columns = conn.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position", (SCHEMA, table)).fetchall()
    if not columns:
        raise RuntimeError(f"{SCHEMA}.{table} does not exist")
    return pa.schema([(name, _ARROW[kind]) for name, kind in columns])


def fetch(conn: psycopg.Connection, table: str, schema: pa.Schema, source: str, ticker: str, day: str) -> pa.Table:
    """A session of a ticker, in the order of the contracts. Doubles travel as
    the shortest text that reads back the same double, instants as whole
    microseconds."""
    stamps = [f.name for f in schema if pa.types.is_timestamp(f.type)]
    columns = sql.SQL(", ").join(
        sql.SQL("(extract(epoch FROM {0}) * 1000000)::bigint AS {0}" if f.name in stamps else "{}").format(
            sql.Identifier(f.name)) for f in schema)
    query = sql.SQL(
        "COPY (SELECT {} FROM {}.{} WHERE source = {} AND date = {}::date AND ticker = {} "
        'ORDER BY expiry, root COLLATE "C", option_type COLLATE "C", strike) TO STDOUT (FORMAT csv, HEADER)'
    ).format(columns, sql.Identifier(SCHEMA), sql.Identifier(table), sql.Literal(source), sql.Literal(day),
             sql.Literal(ticker))
    buffer = pa.BufferOutputStream()
    with conn.cursor() as cur, cur.copy(query) as copy:
        for chunk in copy:
            buffer.write(chunk)
    rows = pcsv.read_csv(
        pa.BufferReader(buffer.getvalue()),
        read_options=pcsv.ReadOptions(use_threads=False),
        convert_options=pcsv.ConvertOptions(
            column_types={f.name: pa.int64() if f.name in stamps else f.type for f in schema},
            null_values=[""], strings_can_be_null=True))
    return rows.cast(schema)


# --------------------------------------------------------------------- files


def footer(path: Path) -> Optional[dict]:
    """What a file says it was copied from, None if it is not a readable copy."""
    try:
        found = (pq.read_metadata(path).metadata or {}).get(FOOTER)
        return json.loads(found) if found else None
    except (OSError, pa.ArrowInvalid, ValueError):
        return None


def stored_parts(root: Path, table: str) -> Iterator[Part]:
    for path in sorted((root / table).glob("*/*/*.parquet")):
        yield table, path.parent.parent.name, path.parent.name, path.stem


def same(sent: pa.Table, stored: pa.Table) -> bool:
    """Every value identical, a NaN being equal to a NaN, a NULL only to a NULL."""
    if sent.num_rows != stored.num_rows or sent.column_names != stored.column_names:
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


def check_session(rows: pa.Table, part: Part, day: str, expected: int) -> None:
    """The count the registry has, no key twice, no key incomplete."""
    name = f"{'/'.join(part)} {day}"
    if rows.num_rows != expected:
        raise Mismatch(f"{name}: {rows.num_rows} rows, the registry says {expected}")
    keys = rows.select(KEY)
    if any(keys[c].null_count for c in KEY):
        raise Mismatch(f"{name}: a NULL in the key")
    distinct = keys.group_by(list(KEY)).aggregate([]).num_rows
    if distinct != rows.num_rows:
        raise Mismatch(f"{name}: {rows.num_rows - distinct} duplicate rows")


def write_part(root: Path, part: Part, rows: pa.Table, sessions: Sessions) -> int:
    """Writes the file, reads it back, then gives it its name. Returns its bytes."""
    path = path_of(root, part)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".partial")
    said = {"format": FORMAT, "sessions": sessions, "copied_at": datetime.now().astimezone().isoformat(timespec="seconds")}
    try:
        with pq.ParquetWriter(partial, rows.schema, compression="zstd", compression_level=3) as writer:
            writer.write_table(rows, row_group_size=ROW_GROUP)
            writer.add_key_value_metadata({FOOTER: json.dumps(said).encode()})
        with open(partial, "rb") as f:
            os.fsync(f.fileno())
        if footer(partial) != said or not same(rows, pq.read_table(partial, partitioning=None)):
            raise Mismatch(f"{'/'.join(part)}: the file does not read back as written")
        size = partial.stat().st_size
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
    return size


def is_current(root: Path, part: Part, sessions: Sessions, columns: Sequence[str]) -> Tuple[bool, List[str]]:
    """(whether the file holds these sessions as loaded, the sessions it holds
    that the registry no longer has)."""
    path = path_of(root, part)
    said = footer(path) if path.exists() else None
    if said is None:
        return False, []
    lost = sorted(d for d, (rows, _) in said["sessions"].items() if rows and not sessions.get(d, [0])[0])
    current = said["format"] == FORMAT and said["sessions"] == sessions and pq.read_schema(path).names == list(columns)
    return current, lost


# ------------------------------------------------------------------ commands


@dataclass
class Limits:
    """When to stop: free disk where the copy goes, memory of the machine."""

    min_free_gb: float = 0.0
    min_memory_gb: float = 0.0
    max_copy_gb: float = float("inf")

    def check(self, root: Path, copied: int = 0) -> None:
        free = shutil.disk_usage(root).free / 1e9
        if free < self.min_free_gb:
            raise Stop(f"{free:.1f} GB of disk free, under {self.min_free_gb:g}")
        if copied / 1e9 > self.max_copy_gb:
            raise Stop(f"{copied / 1e9:.1f} GB written, over {self.max_copy_gb:g}")
        if self.min_memory_gb:
            with open("/proc/meminfo") as f:
                available = next(int(line.split()[1]) for line in f if line.startswith("MemAvailable")) / 1048576
            if available < self.min_memory_gb:
                raise Stop(f"{available:.1f} GB of memory available, under {self.min_memory_gb:g}")


@contextmanager
def only_one(root: Path) -> Iterator[None]:
    """One writer at a time on a copy."""
    with open(root / ".lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stop("another copy is running")
        yield


def copy(conn: psycopg.Connection, root: Path, tables: Sequence[str] = TABLES, limits: Limits = Limits(),
         prune: bool = False) -> Report:
    """Brings the files up to date with the registries. What is done stays done
    if it stops on the way."""
    report = Report()
    root.mkdir(parents=True, exist_ok=True)
    with only_one(root):
        for left in root.glob("*/*/*/*.partial"):
            left.unlink()
        for table in tables:
            schema, wanted = schema_of(conn, table), registry(conn, table)
            conn.rollback()
            if not wanted:
                report.problem(f"{table}: its registry is empty, nothing is copied or removed")
                continue
            for part in stored_parts(root, table):
                if part in wanted:
                    continue
                if prune:
                    path_of(root, part).unlink()
                    logger.warning("%s: no longer in Postgres, removed", "/".join(part))
                else:
                    report.problem(f"{'/'.join(part)}: no longer in Postgres, file kept (--prune removes it)")
            stale: Dict[Tuple[str, str], List[str]] = {}
            current = 0
            for part, sessions in wanted.items():
                if is_current(root, part, sessions, schema.names)[0]:
                    current += 1
                else:
                    stale.setdefault((part[3], part[1]), []).append(part[2])
            report.current += current
            files = sum(map(len, stale.values()))
            logger.info("%s: %d files up to date, %d to write", table, current, files)
            start, done = time.monotonic(), 0
            for (month, source), tickers in sorted(stale.items(), reverse=True):  # the latest first
                _copy_month(conn, root, table, schema, source, month, sorted(tickers), limits, prune, report)
                done += len(tickers)
                logger.info("%s %s %s: %d/%d files, %.2f GB written, %.0f s", table, source, month, done, files,
                            report.bytes / 1e9, time.monotonic() - start)
    return report


def _copy_month(conn, root, table, schema, source, month, tickers, limits, prune, report) -> None:
    """The stale files of one source and month, from one snapshot of the database."""
    try:
        now = registry(conn, table, source, month)
        for ticker in tickers:
            part = (table, source, ticker, month)
            sessions = now.get(part)
            if sessions is None:
                continue  # gone since the registry was read: the next run reports it
            limits.check(root, report.bytes)
            lost = is_current(root, part, sessions, schema.names)[1]
            if lost and not prune:
                report.problem(f"{'/'.join(part)}: {len(lost)} sessions no longer in Postgres ({lost[0]}...), "
                               "file kept (--prune accepts the loss)")
                continue
            try:
                days = []
                for day, (rows, _) in sessions.items():
                    if rows:
                        days.append(fetch(conn, table, schema, source, ticker, day))
                        check_session(days[-1], part, day, rows)
                whole = pa.concat_tables(days) if days else schema.empty_table()
                report.bytes += write_part(root, part, whole, sessions)
            except Mismatch as error:
                report.problem(str(error))
                continue
            report.written += 1
            report.rows += whole.num_rows
            report.sessions += len(days)
    finally:
        conn.rollback()


def verify(conn: psycopg.Connection, root: Path, tables: Sequence[str] = TABLES, every: int = 1,
           limits: Limits = Limits()) -> Report:
    """Reads one session in `every` again from Postgres and compares it with
    the file's, value by value; then the rows of each table, counted in the
    table itself, with those of the files: a row the registry does not know
    would be missing from the copy."""
    report = Report()
    for table in tables:
        schema, wanted = schema_of(conn, table), registry(conn, table)
        conn.rollback()
        for part in set(stored_parts(root, table)) - set(wanted):
            report.problem(f"{'/'.join(part)}: no longer in Postgres")
        seen, held, current, compared = 0, {}, 0, 0
        for part, planned in sorted(wanted.items()):
            limits.check(root)
            _, source, ticker, month = part
            sessions = registry(conn, table, source, month).get(part, {})
            if not is_current(root, part, sessions, schema.names)[0]:
                report.problem(f"{'/'.join(part)}: missing or out of date, run copy")
                conn.rollback()
                continue
            stored = pq.read_table(path_of(root, part), partitioning=None)
            held[source, ticker] = held.get((source, ticker), 0) + stored.num_rows
            for day, (rows, _) in sessions.items():
                seen += 1
                if (seen - 1) % every:
                    continue
                of_day = stored.filter(pc.equal(stored["date"], pa.scalar(date.fromisoformat(day))))
                try:
                    check_session(of_day, part, day, rows)
                    if not same(fetch(conn, table, schema, source, ticker, day), of_day):
                        raise Mismatch(f"{'/'.join(part)} {day}: not the values of Postgres")
                except Mismatch as error:
                    report.problem(str(error))
                compared += 1
                report.rows += rows
            current += 1
            conn.rollback()
        report.current += current
        report.sessions += compared
        counted = {(s, t): n for s, t, n in conn.execute(
            sql.SQL("SELECT source, ticker, count(*) FROM {}.{} GROUP BY 1, 2").format(
                sql.Identifier(SCHEMA), sql.Identifier(table)))}
        conn.rollback()
        for who in sorted(set(counted) | set(held)):
            if counted.get(who, 0) != held.get(who, 0):
                report.problem(f"{table}/{'/'.join(who)}: {counted.get(who, 0)} rows in Postgres, {held.get(who, 0)} in the files")
        logger.info("%s: %d files, %d of %d sessions compared, %d rows in Postgres, %d in the files", table,
                    current, compared, seen, sum(counted.values()), sum(held.values()))
    return report


def status(conn: psycopg.Connection, root: Path, tables: Sequence[str] = TABLES) -> Report:
    """What there is, and what a copy would write. Reads the footers only."""
    report = Report()
    for table in tables:
        names, wanted = schema_of(conn, table).names, registry(conn, table)
        conn.rollback()
        current = sum(is_current(root, part, sessions, names)[0] for part, sessions in wanted.items())
        size = sum(path_of(root, part).stat().st_size for part in stored_parts(root, table))
        logger.info("%s: %d of %d files up to date, %.2f GB", table, current, len(wanted), size / 1e9)
        report.current += current
        report.written += len(wanted) - current
    return report


def add_arguments(parser: argparse.ArgumentParser, root: Optional[Path] = None, min_free_gb: float = 14.0) -> None:
    parser.add_argument("action", choices=("copy", "verify", "status"))
    parser.add_argument("root", type=Path, nargs=None if root is None else "?", default=root,
                        help="the folder of the copy" + ("" if root is None else f" (default: {root})"))
    parser.add_argument("--table", action="append", choices=TABLES, help="this table only (repeatable)")
    parser.add_argument("--prune", action="store_true", help="copy: follow Postgres when it lost sessions")
    parser.add_argument("--every", type=int, default=1, help="verify: one session in this many")
    parser.add_argument("--min-free-gb", type=float, default=min_free_gb,
                        help="stop under this much free disk")
    parser.add_argument("--min-memory-gb", type=float, default=5.0,
                        help="stop under this much memory available")
    parser.add_argument("--max-copy-gb", type=float, default=9.0, help="copy: written by one run at most")


def run(args: argparse.Namespace, conninfo: str = "") -> int:
    """0: up to date. 1: a problem was found. 3: stopped before the end, run it again."""
    tables = args.table or TABLES
    limits = Limits(args.min_free_gb, args.min_memory_gb, args.max_copy_gb)
    with connect(conninfo) as conn:
        try:
            if args.action == "copy":
                report = copy(conn, args.root, tables, limits, args.prune)
                logger.info("%d files written (%d sessions, %d rows, %.2f GB), %d already up to date", report.written,
                            report.sessions, report.rows, report.bytes / 1e9, report.current)
            elif args.action == "verify":
                report = verify(conn, args.root, tables, max(1, args.every), limits)
            else:
                report = status(conn, args.root, tables)
        except Stop as why:
            logger.error("STOPPED: %s. What is written is good; run it again to go on.", why)
            return 3
    logger.info("%d problem(s)", len(report.problems))
    return 1 if report.problems else 0


def stop_on_signals() -> None:
    """A signal ends the run as a full disk does: unfinished file removed, the others kept."""
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, _asked_to_stop)


def _asked_to_stop(signum, frame) -> None:
    raise Stop(f"signal {signal.Signals(signum).name}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    add_arguments(parser)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S", stream=sys.stdout)
    stop_on_signals()
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
