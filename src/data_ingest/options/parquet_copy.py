"""Copies the option history from Postgres to its Parquet files, and compares
them: `options.chain_history` and `options.chain_history_iv`.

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

Where the loads write the files themselves (`option_store`), this is what
fills them the first time, repairs them, and compares them with the tables.
`restore` goes the other way, for the tables that `OPTION_STORE=files` left
behind, and `check` reads the files, or a backup of them, without the tables.
"""

from __future__ import annotations

import argparse
import fcntl
import logging
import shutil
import signal
import time
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

import psycopg
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pcsv
import pyarrow.parquet as pq
from psycopg import sql

from . import option_files
from .option_files import FORMAT, TABLES, Part, Sessions, path_of
from .option_store import Mismatch, Store, check_keys, footer, let_read, locked, prepare, publish, read_file, same, store

logger = logging.getLogger("data_ingest.parquet_copy")

SCHEMA = "options"

_ARROW = {
    "text": pa.string(), "date": pa.date32(), "double precision": pa.float64(), "integer": pa.int32(),
    "bigint": pa.int64(), "timestamp with time zone": pa.timestamp("us", "UTC"),
}


class Stop(Exception):
    """The copy must not go on: disk or memory short, or asked to stop."""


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


def schema_of(conn: psycopg.Connection, table: str, schema: Optional[str] = None) -> pa.Schema:
    schema = schema or SCHEMA
    columns = conn.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position", (schema, table)).fetchall()
    if not columns:
        raise RuntimeError(f"{schema}.{table} does not exist")
    return pa.schema([(name, _ARROW[kind]) for name, kind in columns])


def fetch(conn: psycopg.Connection, table: str, schema: pa.Schema, source: str, ticker: str, first: date, last: date,
          db_schema: Optional[str] = None) -> pa.Table:
    """The sessions of a ticker from `first` to `last`, in the order of the files.
    Doubles travel as
    the shortest text that reads back the same double, instants as whole
    microseconds."""
    stamps = [f.name for f in schema if pa.types.is_timestamp(f.type)]
    columns = sql.SQL(", ").join(
        sql.SQL("(extract(epoch FROM {0}) * 1000000)::bigint AS {0}" if f.name in stamps else "{}").format(
            sql.Identifier(f.name)) for f in schema)
    query = sql.SQL(
        "COPY (SELECT {} FROM {}.{} WHERE source = {} AND date BETWEEN {}::date AND {}::date AND ticker = {} "
        'ORDER BY date, expiry, root COLLATE "C", option_type COLLATE "C", strike) TO STDOUT (FORMAT csv, HEADER)'
    ).format(columns, sql.Identifier(db_schema or SCHEMA), sql.Identifier(table), sql.Literal(source),
             sql.Literal(first.isoformat()), sql.Literal(last.isoformat()), sql.Literal(ticker))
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


def stored_parts(root: Path, table: str) -> Iterator[Part]:
    for path in sorted((root / table).glob("*/*/*.parquet")):
        yield table, path.parent.parent.name, path.parent.name, path.stem


def check_session(rows: pa.Table, part: Part, day: str, expected: int) -> None:
    """The count the registry has, no key twice, no key incomplete."""
    name = f"{'/'.join(part)} {day}"
    if rows.num_rows != expected:
        raise Mismatch(f"{name}: {rows.num_rows} rows, the registry says {expected}")
    check_keys(rows, name)


def is_current(root: Path, part: Part, sessions: Sessions, columns: Optional[Sequence[str]]) -> Tuple[bool, List[str]]:
    """(whether the file holds these sessions as loaded, the sessions it holds
    that the registry no longer has)."""
    path = path_of(root, part)
    said = footer(path) if path.exists() else None
    if said is None:
        return False, []
    lost = sorted(d for d, (rows, _) in said["sessions"].items() if rows and not sessions.get(d, [0])[0])
    current = said["format"] == FORMAT and said["sessions"] == sessions and (
        columns is None or set(pq.read_schema(path).names) == set(columns))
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
        _remove_partials(root)
        for held in (root, *(p for table in TABLES for p in (root / table, *(root / table).rglob("*")) if p.exists())):
            let_read(held)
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
                    _prune(conn, root, part)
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


def _prune(conn: psycopg.Connection, root: Path, part: Part) -> None:
    """Removes a file the registry does not know, asked again under its lock: a
    load may have written it since."""
    with locked(root, [part]):
        known = registry(conn, part[0], part[1], part[3]).get(part)
        conn.rollback()
        if known is None:
            path_of(root, part).unlink(missing_ok=True)
            logger.warning("%s: no longer in Postgres, removed", "/".join(part))


def _remove_partials(root: Path) -> None:
    """What a writer that was killed left. One at work holds its lock."""
    for left in root.glob("*/*/*/*.partial"):
        part = (*left.relative_to(root).parts[:3], left.stem)
        try:
            with locked(root, [part], wait=False):
                left.unlink(missing_ok=True)
        except BlockingIOError:
            pass


def _copy_month(conn, root, table, schema, source, month, tickers, limits, prune, report) -> None:
    """The stale files of one source and month, from one snapshot of the
    database, taken once no other writer is at them."""
    with locked(root, [(table, source, ticker, month) for ticker in tickers]):
        _copy_locked(conn, root, table, schema, source, month, tickers, limits, prune, report)


def _copy_locked(conn, root, table, schema, source, month, tickers, limits, prune, report) -> None:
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
                        days.append(fetch(conn, table, schema, source, ticker, *[date.fromisoformat(day)] * 2))
                        check_session(days[-1], part, day, rows)
                whole = pa.concat_tables(days) if days else schema.empty_table()
                report.bytes += prepare(root, part, whole, sessions).stat().st_size
                publish(path_of(root, part))
            except Mismatch as error:
                report.problem(str(error))
                continue
            report.written += 1
            report.rows += whole.num_rows
            report.sessions += len(days)
    finally:
        conn.rollback()


def verify(conn: psycopg.Connection, root: Path, tables: Sequence[str] = TABLES, every: int = 1,
           limits: Limits = Limits(), loaded_since: Optional[date] = None) -> Report:
    """Reads one session in `every` again from Postgres and compares it with
    the file's, value by value; then the rows of each table, counted in the
    table itself, with those of the files: a row the registry does not know
    would be missing from the copy. With `loaded_since`, only the sessions
    loaded or computed from that day (UTC) are compared, every file is still
    checked against the registry by its footer, and nothing is counted."""
    after = 0 if loaded_since is None else (loaded_since - date(1970, 1, 1)).days * 86_400_000_000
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
            due = {day: counted for day, counted in sessions.items() if counted[1] >= after}
            if not due:
                current += 1
                conn.rollback()
                continue
            try:
                stored = read_file(path_of(root, part))
            except (OSError, pa.ArrowInvalid) as error:
                report.problem(f"{'/'.join(part)}: damaged ({error})")
                conn.rollback()
                continue
            held[source, ticker] = held.get((source, ticker), 0) + stored.num_rows
            for day, (rows, _) in due.items():
                seen += 1
                if (seen - 1) % every:
                    continue
                of_day = stored.filter(pc.equal(stored["date"], pa.scalar(date.fromisoformat(day))))
                try:
                    check_session(of_day, part, day, rows)
                    if not same(fetch(conn, table, schema, source, ticker, *[date.fromisoformat(day)] * 2), of_day):
                        raise Mismatch(f"{'/'.join(part)} {day}: not the values of Postgres")
                except Mismatch as error:
                    report.problem(str(error))
                compared += 1
                report.rows += rows
            current += 1
            conn.rollback()
        report.current += current
        report.sessions += compared
        if loaded_since is not None:
            logger.info("%s: %d files as the registry says, %d of %d sessions loaded since %s compared", table, current,
                        compared, seen, loaded_since)
            continue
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


def check(conn: psycopg.Connection, root: Path, tables: Sequence[str] = TABLES, limits: Limits = Limits()) -> Report:
    """Reads every file whole, each page against its checksum, and compares its
    sessions with the registry and its rows with both. Needs no table: for a
    backup, or once the files are alone."""
    report = Report()
    for table in tables:
        wanted = registry(conn, table)
        conn.rollback()
        if not wanted:
            report.problem(f"{table}: its registry is empty")
        rows = 0
        for part in sorted(set(wanted) | set(stored_parts(root, table))):
            limits.check(root)
            name, sessions = "/".join(part), wanted.get(part, {})
            if not _settled(conn, root, part, sessions, None):
                report.problem(f"{name}: not what the registry says")
                continue
            try:
                # The file and its footer together: a load may just have replaced it.
                with pq.ParquetFile(path_of(root, part), page_checksum_verification=True) as file:
                    said = option_files.said(file.metadata)["sessions"]
                    stored = file.read(["source", "ticker", "date", "expiry", "root", "option_type", "strike"])
                    for column in set(file.schema_arrow.names) - set(stored.column_names):
                        file.read([column])
                check_keys(stored, name)
                counted = {day.isoformat(): n for day, n in
                           stored.group_by("date").aggregate([([], "count_all")]).select(["date", "count_all"]).to_pandas()
                           .itertuples(index=False)}
                if counted != {day: n for day, (n, _) in said.items() if n}:
                    raise Mismatch(f"{name}: not the rows its footer says")
                if stored.num_rows and (pc.unique(stored["source"]).to_pylist(), pc.unique(stored["ticker"]).to_pylist()) != (
                        [part[1]], [part[2]]):
                    raise Mismatch(f"{name}: rows of another source or ticker")
            except Mismatch as error:
                report.problem(str(error))
                continue
            except (OSError, pa.ArrowInvalid) as error:
                report.problem(f"{name}: damaged ({error})")
                continue
            report.current += 1
            report.sessions += len(counted)
            report.rows += stored.num_rows
            rows += stored.num_rows
        logger.info("%s: %d rows read", table, rows)
    return report


def _create_missing(conninfo: str, tables: Sequence[str]) -> None:
    """The tables that were dropped, empty, as their loads create them."""
    from ..core.database import Database
    from ..registry import get_source

    db = Database(conninfo)
    for table, name in (("chain_history", "chain-history-thetadata"), ("chain_history_iv", "options-chain-history-iv")):
        source = get_source(name)
        spec = replace(source.table, schema=SCHEMA)
        if table in tables and not db.table_exists(spec):
            db.ensure_table(spec, source.write_mode)


def restore(conn: psycopg.Connection, root: Path, tables: Sequence[str] = TABLES, limits: Limits = Limits(),
            loaded_since: Optional[date] = None) -> Report:
    """Gives the tables the rows of the files: what `OPTION_STORE=files` kept
    from them. Every session that differs is replaced, one file a transaction,
    and compared again before the commit. With `loaded_since`, only the sessions
    loaded or computed from that day (UTC). `conn` must be able to write."""
    after = 0 if loaded_since is None else (loaded_since - date(1970, 1, 1)).days * 86_400_000_000
    report = Report()
    for table in tables:
        schema = schema_of(conn, table)
        wanted = registry(conn, table)
        conn.rollback()
        for part in sorted(wanted):
            if not any(loaded >= after for _, loaded in wanted[part].values()):
                continue
            limits.check(root)
            try:
                with locked(root, [part]):
                    _restore_part(conn, root, part, schema, after, report)
            except (Mismatch, OSError, pa.ArrowInvalid) as error:
                report.problem(f"{'/'.join(part)}: {error}")
            finally:
                conn.rollback()
        logger.info("%s: %d sessions restored so far", table, report.sessions)
    return report


def _restore_part(conn, root: Path, part: Part, schema: pa.Schema, after: int, report: Report) -> None:
    table, source, ticker, month = part
    sessions = registry(conn, table, source, month).get(part, {})
    if not is_current(root, part, sessions, schema.names)[0]:
        raise Mismatch("not what the registry says, nothing is restored from it")
    stored = read_file(path_of(root, part)).select(schema.names)
    target = sql.SQL("{}.{}").format(sql.Identifier(SCHEMA), sql.Identifier(table))
    sessions_restored = rows_restored = 0
    for day, (rows, loaded) in sessions.items():
        if loaded < after:
            continue
        on = date.fromisoformat(day)
        of_day = stored.filter(pc.equal(stored["date"], pa.scalar(on)))
        check_session(of_day, part, day, rows)
        if same(fetch(conn, table, schema, source, ticker, on, on), of_day):
            continue
        conn.execute(sql.SQL("DELETE FROM {} WHERE source = %s AND ticker = %s AND date = %s").format(target),
                     (source, ticker, on))
        if rows:
            text = pa.BufferOutputStream()
            pcsv.write_csv(of_day, text)
            with conn.cursor() as cur, cur.copy(sql.SQL("COPY {} ({}) FROM STDIN (FORMAT csv, HEADER)").format(
                    target, sql.SQL(", ").join(map(sql.Identifier, of_day.column_names)))) as sink:
                sink.write(text.getvalue().to_pybytes())
        if not same(fetch(conn, table, schema, source, ticker, on, on), of_day):
            raise Mismatch(f"{day}: Postgres does not read back the file's values")
        sessions_restored += 1
        rows_restored += rows
    conn.commit()
    report.sessions += sessions_restored
    report.rows += rows_restored


def _settled(conn: psycopg.Connection, root: Path, part: Part, sessions: Sessions, names: Optional[Sequence[str]]) -> bool:
    """Whether a file is what the registry says. A write gives the file its name
    just before it commits, so one that differs is looked at again under its lock."""
    if is_current(root, part, sessions, names)[0]:
        return True
    if not (root / ".locks").is_dir():  # a backup: no writer
        return False
    with locked(root, [part]):
        now = registry(conn, part[0], part[1], part[3]).get(part)
        conn.rollback()
        return not path_of(root, part).exists() if now is None else is_current(root, part, now, names)[0]


def status(conn: psycopg.Connection, root: Path, tables: Sequence[str] = TABLES) -> Report:
    """What there is, and what a copy would write. Reads the footers only."""
    report = Report()
    for table in tables:
        # Once the files are alone, the table may be gone: its registry is not.
        names = schema_of(conn, table).names if store().writes_tables else None
        wanted = registry(conn, table)
        conn.rollback()
        current = sum(is_current(root, part, sessions, names)[0] for part, sessions in wanted.items())
        size = sum(path_of(root, part).stat().st_size for part in stored_parts(root, table))
        logger.info("%s: %d of %d files up to date, %.2f GB", table, current, len(wanted), size / 1e9)
        report.current += current
        report.written += len(wanted) - current
        if store().writes_files:  # the loads keep them current: one that is not is a fault
            for part in sorted(set(wanted) | set(stored_parts(root, table))):
                if not _settled(conn, root, part, wanted.get(part, {}), names):
                    report.problem(f"{'/'.join(part)}: not what the registry says")
    return report


def add_arguments(parser: argparse.ArgumentParser, root: Optional[Path] = None, min_free_gb: float = 14.0) -> None:
    parser.add_argument("action", choices=("copy", "verify", "check", "restore", "status"))
    parser.add_argument("root", type=Path, nargs=None if root is None else "?", default=root,
                        help="the folder of the copy" + ("" if root is None else f" (default: {root})"))
    parser.add_argument("--table", action="append", choices=TABLES, help="this table only (repeatable)")
    parser.add_argument("--prune", action="store_true", help="copy: follow Postgres when it lost sessions")
    parser.add_argument("--every", type=int, default=1, help="verify: one session in this many")
    parser.add_argument("--loaded-since", type=date.fromisoformat, metavar="DATE",
                        help="verify, restore: only the sessions loaded or computed from this day (verify then counts no table)")
    parser.add_argument("--min-free-gb", type=float, default=min_free_gb,
                        help="stop under this much free disk")
    parser.add_argument("--min-memory-gb", type=float, default=5.0,
                        help="stop under this much memory available")
    parser.add_argument("--max-copy-gb", type=float, default=9.0, help="copy: written by one run at most")


def run(args: argparse.Namespace, conninfo: str = "") -> int:
    """0: up to date. 1: a problem was found. 3: stopped before the end, run it again."""
    if args.action == "copy" and store() is Store.FILES:
        logger.error("OPTION_STORE=files: the tables are no longer written, there is nothing to copy from them")
        return 1
    if args.action == "restore" and store() is not Store.FILES_FIRST:
        logger.error("restore needs OPTION_STORE=files-first: the loads then write the tables again, and nothing "
                     "reads them yet (docs/option-parquet.md, \"Going back\")")
        return 1
    tables = args.table or TABLES
    limits = Limits(args.min_free_gb, args.min_memory_gb, args.max_copy_gb)
    if args.action == "restore":
        _create_missing(conninfo, tables)
    with psycopg.connect(conninfo, options="-c timezone=UTC -c datestyle=ISO -c extra_float_digits=1") if (
            args.action == "restore") else connect(conninfo) as conn:
        try:
            if args.action == "copy":
                report = copy(conn, args.root, tables, limits, args.prune)
                logger.info("%d files written (%d sessions, %d rows, %.2f GB), %d already up to date", report.written,
                            report.sessions, report.rows, report.bytes / 1e9, report.current)
            elif args.action == "verify":
                report = verify(conn, args.root, tables, max(1, args.every), limits, args.loaded_since)
            elif args.action == "check":
                report = check(conn, args.root, tables, limits)
                logger.info("%d files read whole, %d sessions, %d rows", report.current, report.sessions, report.rows)
            elif args.action == "restore":
                report = restore(conn, args.root, tables, limits, args.loaded_since)
                logger.info("%d sessions (%d rows) written to Postgres", report.sessions, report.rows)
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
