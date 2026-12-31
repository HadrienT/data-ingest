"""Command line for the ingestion engine.

    ingest list                       what sources exist
    ingest run sp500-prices           routine run over the source's lookback
    ingest run sp500-prices --full    backfill the whole history
    ingest run --all                  every source, routine window
    ingest run dtcc-swap-rates --since 2025-06-02 --until 2025-06-13 --dry-run
                                      what a run would change, writing nothing
    ingest status                     what is stored, per source
    ingest parquet-copy copy          fill the Parquet files of the option history from Postgres
    ingest capture                    record Bitstamp order books until stopped
    ingest paper-maker                run the paper market maker on the recorded book until stopped
    ingest capture-verify FILE        replay a recorded day against the exchange's snapshots
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import List, Optional

from .config import (CAPTURE_DIR, CAPTURE_MAX_DAYS, CAPTURE_MAX_GB, DERIBIT_BOARDS_MAX_GB, DERIBIT_DIR,
                     DERIBIT_TRADES_MAX_GB, LOG_FORMAT, LOG_LEVEL, PARQUET_DIR, PARQUET_MIN_FREE_GB, dsn)
from .core.database import Database, read_only
from .core.runner import routine_window, run_order, run_source
from .core.source import Window
from .options import parquet_copy
from .registry import all_sources, get_source

logger = logging.getLogger("data_ingest")


def schedule_label(source) -> str:
    """The cron of a source, what it runs after when it has inputs, or
    "manual" for a source run by hand only."""
    if source.inputs:
        return f"after {','.join(source.inputs)}"
    return source.schedule or "manual"


def cmd_list(args: argparse.Namespace) -> int:
    sources = all_sources()
    if not sources:
        if not args.porcelain:
            print("No sources registered.")
        return 0
    if args.porcelain:
        # Machine-readable name/schedule pairs, for scripting against the
        # registry without importing it (schedules are also read directly by
        # airflow/dags/data_ingest_dags.py, which runs in the same process).
        for source in sources:
            print(f"{source.name}\t{schedule_label(source)}")
        return 0
    width = max(len(s.name) for s in sources)
    for source in sources:
        print(f"{source.name:<{width}}  {source.table.qualified:<22} {source.write_mode.value:<9} {schedule_label(source):<16} {source.description}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    # A dry run cannot write: Postgres refuses it.
    db = Database(read_only(dsn()) if args.dry_run else dsn())
    # --all is every scheduled source: a manual one (a loader of files on the
    # host, hours long) runs only when it is named.
    scheduled = [s for s in all_sources() if s.schedule is not None or s.inputs]
    sources = run_order(scheduled if args.all else [get_source(name) for name in args.source])
    if args.product:
        try:
            sources = [source.only(args.product) for source in sources]
        except ValueError as exc:
            logger.error("%s", exc)
            return 2

    failures: List[str] = []
    for source in sources:
        if args.full:
            window = Window.everything()
        elif args.since:
            window = Window(start=date.fromisoformat(args.since),
                            end=date.fromisoformat(args.until) if args.until else date.today())
        else:
            window = routine_window(db, source)
        try:
            if args.dry_run:
                print(source.plan(db, window))
                continue
            run_source(db, source, window)
        except Exception:
            # With --all, one broken upstream must not stop the others.
            logger.exception("[%s] run failed", source.name)
            failures.append(source.name)

    if failures:
        logger.error("Failed sources: %s", ", ".join(failures))
        return 1
    return 0


#: Above this many rows (the planner's estimate), `ingest status` shows the
#: estimate rather than counting, and gives the date range only when an index
#: answers it: a count or a MIN/MAX over a table of that size is a full scan
#: of it (options.chain_history: about 150M rows, tens of GB, #75).
EXACT_COUNT_LIMIT = 5_000_000


@dataclass(frozen=True)
class Stored:
    """What `ingest status` says of a source's rows."""

    rows: int
    how: str  # "counted", "estimated" (planner) or "registry" (Source.stored_rows)
    first: Optional[object] = None
    last: Optional[object] = None
    bounded: bool = True  # False when the range was not read: it needs a full scan


def stored(db: Database, source, exact_limit: int = EXACT_COUNT_LIMIT) -> Stored:
    """The rows of `source` and the range of the column that dates them.

    A source declaring one dataset (`Source.datasets`) is that dataset's
    slice of its table (the `source` column of a shared table), dated by the
    dataset's column; any other source is its whole table, dated by its
    first DATE column. Read without scanning a large table: the rows from
    the source's registry when it keeps one, else counted below
    `exact_limit` and estimated above; the range read only through an
    index on a large table."""
    datasets = source.datasets()
    where = datasets[0].where if len(datasets) == 1 else ()
    dated = datasets[0].column if len(datasets) == 1 else None
    dated = dated or next((c.name for c in source.table.columns if c.type == "DATE"), None)

    rows, how = source.stored_rows(db), "registry"
    if rows is None:
        rows, how = db.estimated_rows(source.table, where), "estimated"
        if rows < exact_limit:
            rows, how = db.row_count(source.table, where), "counted"
    if dated is None:
        return Stored(rows, how)
    large = rows >= exact_limit and source.load_registry is None
    found = db.bounds(source.dated_table, dated, where, indexed_only=large)
    if found is None:
        return Stored(rows, how, bounded=False)
    return Stored(rows, how, *found)


def status_line(name: str, table: str, s: Stored) -> str:
    count = f"~{s.rows}" if s.how == "estimated" else str(s.rows)
    span = f"{s.first} -> {s.last}" if s.bounded else "? -> ? (no index on the date)"
    notes = {"estimated": "  (rows estimated)", "registry": "  (rows from the load registry)"}
    return f"{name:<16} {table:<22} {count:>10} rows  {span}{notes.get(s.how, '')}"


def cmd_status(_args: argparse.Namespace) -> int:
    db = Database(dsn())
    for source in all_sources():
        if not db.table_exists(source.dated_table):
            print(f"{source.name:<16} {source.table.qualified:<22} not created yet")
            continue
        print(status_line(source.name, source.table.qualified, stored(db, source)))
    return 0


def cmd_parquet_copy(args: argparse.Namespace) -> int:
    parquet_copy.stop_on_signals()
    return parquet_copy.run(args, dsn())


def cmd_capture(args: argparse.Namespace) -> int:
    from .capture.service import run

    async def until_stopped() -> None:
        # `docker stop` sends SIGTERM: end like Ctrl-C does, closing the files.
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
        pairs = [pair for pair in args.pair.split(",") if pair]
        await run(Path(args.dir), pairs, args.check_interval, int(args.max_gb * 1e9), args.max_days, args.port)

    try:
        asyncio.run(until_stopped())
    except (KeyboardInterrupt, asyncio.CancelledError):
        logger.info("Capture stopped")
    return 0


def cmd_capture_verify(args: argparse.Namespace) -> int:
    from .capture.verify import format_report, save_count, verify

    failed = False
    for name in args.file:
        report = verify(Path(name))
        print(format_report(Path(name), report))
        if args.save and save_count(Path(name), report):
            print("  time without data written to the sidecar")
        failed = failed or not report["ok"]
    return 1 if failed else 0


def cmd_paper_maker(args: argparse.Namespace) -> int:
    import threading

    from .paper_maker.service import run

    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    run(Path(args.dir), args.pair, Database(dsn()), args.port, stop)
    logger.info("Paper market maker stopped")
    return 0


def cmd_deribit_record(args: argparse.Namespace) -> int:
    from .deribit.service import run

    async def until_stopped() -> None:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
        await run(Path(args.dir), int(args.boards_max_gb * 1e9), int(args.trades_max_gb * 1e9), args.port)

    try:
        asyncio.run(until_stopped())
    except (KeyboardInterrupt, asyncio.CancelledError):
        logger.info("Deribit recorder stopped")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ingest", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    listing = sub.add_parser("list", help="show the registered sources")
    listing.add_argument("--porcelain", action="store_true", help="tab-separated name and schedule, for scripts")
    listing.set_defaults(func=cmd_list)

    run = sub.add_parser("run", help="ingest one or more sources")
    run.add_argument("source", nargs="*", help="source names; omit with --all")
    run.add_argument("--all", action="store_true", help="run every scheduled source (not the manual ones)")
    run.add_argument("--full", action="store_true", help="fetch the entire history")
    run.add_argument("--since", metavar="YYYY-MM-DD", help="fetch from this date to today, or to --until")
    run.add_argument("--until", metavar="YYYY-MM-DD", help="with --since, the last date to fetch (included)")
    run.add_argument("--product", action="append", metavar="NAME",
                     help="only this product of a source that has several (repeat for more), e.g. 'NA/Swap OIS EUR' "
                          "of dtcc-swap-rates; the rows of the others are left alone")
    run.add_argument("--dry-run", action="store_true",
                     help="say what a computed source would recompute, or how what dtcc-swap-rates would write "
                          "compares with what is stored, and write nothing (the connection is read-only)")
    run.set_defaults(func=cmd_run)

    sub.add_parser("status", help="show what is stored").set_defaults(func=cmd_status)

    parquet = sub.add_parser("parquet-copy", help="the Parquet copy of the option history (docs/option-parquet.md)")
    parquet_copy.add_arguments(parquet, PARQUET_DIR, PARQUET_MIN_FREE_GB)
    parquet.set_defaults(func=cmd_parquet_copy)

    capture = sub.add_parser("capture", help="record an order book feed until stopped")
    capture.add_argument("--pair", default="btcusd", metavar="PAIR[,PAIR...]",
                         help="Bitstamp market symbols, comma-separated (default: btcusd)")
    capture.add_argument("--dir", default=str(CAPTURE_DIR), help="where the day files go (default: CAPTURE_DIR)")
    capture.add_argument("--check-interval", type=float, default=600.0, metavar="SECONDS",
                         help="time between two comparisons with the exchange's book (default: 600)")
    capture.add_argument("--max-gb", type=float, default=CAPTURE_MAX_GB, metavar="GB",
                         help="size of the directory above which the oldest days are removed; "
                              "0 keeps everything (default: CAPTURE_MAX_GB)")
    capture.add_argument("--max-days", type=int, default=CAPTURE_MAX_DAYS, metavar="DAYS",
                         help="days before today whose files are kept, older ones are removed; "
                              "0 keeps them all (default: CAPTURE_MAX_DAYS)")
    capture.add_argument("--port", type=int, default=0, help="port of the health page (default: 0, no page)")
    capture.set_defaults(func=cmd_capture)

    check = sub.add_parser("capture-verify", help="replay recorded day files and report their quality")
    check.add_argument("file", nargs="+", help="event files (.qmev or .qmev.xz)")
    check.add_argument("--save", action="store_true",
                       help="write the time without data into the sidecar of a day that is over and has none "
                            "(recorded before it was counted)")
    check.set_defaults(func=cmd_capture_verify)

    maker = sub.add_parser("paper-maker", help="run the paper market maker on the recorded order book until stopped")
    maker.add_argument("--pair", default="btcusd", help="a pair the capture records (default: btcusd)")
    maker.add_argument("--dir", default=str(CAPTURE_DIR), help="where the day files are (default: CAPTURE_DIR)")
    maker.add_argument("--port", type=int, default=0, help="port of the health page (default: 0, no page)")
    maker.set_defaults(func=cmd_paper_maker)

    deribit = sub.add_parser("deribit-record", help="record Deribit's bitcoin option boards and trades until stopped")
    deribit.add_argument("--dir", default=str(DERIBIT_DIR), help="where the files go (default: DERIBIT_DIR)")
    deribit.add_argument("--boards-max-gb", type=float, default=DERIBIT_BOARDS_MAX_GB, metavar="GB",
                         help="size of the boards above which the oldest days are removed; 0 keeps everything "
                              "(default: DERIBIT_BOARDS_MAX_GB, 5)")
    deribit.add_argument("--trades-max-gb", type=float, default=DERIBIT_TRADES_MAX_GB, metavar="GB",
                         help="size of the trades above which their download stops; 0: no limit "
                              "(default: DERIBIT_TRADES_MAX_GB, 2)")
    deribit.add_argument("--port", type=int, default=8080, help="port of the health page (default: 8080)")
    deribit.set_defaults(func=cmd_deribit_record)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=LOG_LEVEL, format=LOG_FORMAT)

    if args.command == "run" and not args.source and not args.all:
        parser.error("name at least one source, or pass --all")
    if args.command == "run" and args.full and args.since:
        parser.error("--full and --since are mutually exclusive")
    if args.command == "run" and args.until and not args.since:
        parser.error("--until needs --since")
    if args.command == "run" and args.until and date.fromisoformat(args.until) < date.fromisoformat(args.since):
        parser.error(f"--until {args.until} is before --since {args.since}")

    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
