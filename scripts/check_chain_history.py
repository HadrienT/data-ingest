"""The acceptance checks of #50 and #51 on the option chain history.

Reads either what the loaders would write (the files, through the loaders'
own parsers: the default, no database needed) or what is stored
(`--db`, options.chain_history), and prints, per (source, ticker), the
counts and shares of `data_ingest.options.history_checks`: sessions present
and missing, crossed quotes, strikes off the listed grid, SPX and SPXW on the monthly expiries, and the
days that violate put-call parity beyond the spread. Counts only, no
prices: the output can go in an issue.

    python scripts/check_chain_history.py                       # every loader's files
    python scripts/check_chain_history.py --source thetadata    # one of them
    python scripts/check_chain_history.py --db                  # the stored rows (PG* variables)
    python scripts/check_chain_history.py --stats days.csv      # also keep the per-day figures

Runs in parallel (`--workers`, default: the CPUs less two).
"""

from __future__ import annotations

import argparse
import logging
import multiprocessing
import os
import sys
from datetime import date

import pandas as pd

from data_ingest.options import history_checks
from data_ingest.sources._chain_history import TABLE, finish, nyse_sessions
from data_ingest.sources.chain_history_github_mirror import ChainHistoryGitHubMirror
from data_ingest.sources.chain_history_optionsdx import ChainHistoryOptionsDX
from data_ingest.sources.chain_history_thetadata import ChainHistoryThetaData

LOADERS = {"thetadata": ChainHistoryThetaData, "optionsdx": ChainHistoryOptionsDX,
           "github-mirror": ChainHistoryGitHubMirror}

#: Filled before the workers fork: (source, unit) or (source, date, ticker).
_WORK: list = []


def _from_file(index: int) -> list:
    source, unit = _WORK[index]
    return history_checks.day_stats(finish(unit.read(), source, unit.origin))


def _from_db(index: int) -> list:
    import psycopg

    from data_ingest.config import dsn

    source, day, ticker = _WORK[index]
    with psycopg.connect(dsn()) as conn:
        cur = conn.execute(
            f"SELECT {', '.join(TABLE.column_names)} FROM {TABLE.qualified} "
            "WHERE source = %s AND date = %s AND ticker = %s", (source, day, ticker))
        frame = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])
    return history_checks.day_stats(frame)


def _db_work(sources) -> list:
    import psycopg

    from data_ingest.config import dsn

    with psycopg.connect(dsn()) as conn:
        rows = conn.execute(
            "SELECT source, date, ticker FROM options.chain_history_loads WHERE source = ANY(%s) ORDER BY 1, 2, 3",
            (list(sources),)).fetchall()
    return [tuple(r) for r in rows]


def _pct(part, whole) -> str:
    value = history_checks.share(part, whole)
    return "n/a" if value is None else f"{100 * value:.2f} %"


def report(summaries) -> str:
    lines = [
        "| Source | Ticker | Days | First | Last | Sessions missing | Rows | Crossed (bid > ask) | "
        "Parity days | Days violating parity | Pairs outside bid/ask bounds | Monthly expiries with SPX and SPXW |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in summaries:
        monthly = (f"{s.monthly_both_roots} of {s.monthly_expiries} ({', '.join(f'{k}: {v}' for k, v in sorted(s.monthly_roots_seen.items()))})"
                   if s.ticker == "^SPX" else "")
        lines.append(
            f"| {s.source} | {s.ticker} | {s.days} | {s.first} | {s.last} | {len(s.missing)} of {s.sessions} | "
            f"{s.rows:,} | {s.crossed:,} ({_pct(s.crossed, s.two_sided)} of two-sided) | {s.parity_days} | "
            f"{s.parity_violating_days} ({_pct(s.parity_violating_days, s.parity_days)}) | "
            f"{s.parity_bound_violations:,} of {s.parity_pairs:,} ({_pct(s.parity_bound_violations, s.parity_pairs)}) | "
            f"{monthly} |")
    lines.append("")
    for s in summaries:
        if s.missing:
            shown = ", ".join(str(d) for d in s.missing[:30])
            more = f" and {len(s.missing) - 30} more" if len(s.missing) > 30 else ""
            lines.append(f"- {s.source} {s.ticker}: missing {shown}{more}")
    for s in summaries:
        if s.off_grid:
            worst = sorted(s.off_grid.items(), key=lambda item: -item[1])[:30]
            more = f" and {len(s.off_grid) - 30} more sessions" if len(s.off_grid) > 30 else ""
            lines.append(f"- {s.source} {s.ticker}: strikes off the listed grid on "
                         + ", ".join(f"{d} ({n:,} rows)" for d, n in worst) + more)
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", action="append", choices=sorted(LOADERS), help="default: all")
    parser.add_argument("--db", action="store_true", help="check the stored rows instead of the files")
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 4) - 2))
    parser.add_argument("--stats", metavar="CSV", help="write the per-day figures there")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    sources = args.source or sorted(LOADERS)

    _WORK.clear()
    if args.db:
        _WORK.extend(_db_work(sources))
        work = _from_db
    else:
        for source in sources:
            _WORK.extend((source, unit) for unit in LOADERS[source]().units())
        work = _from_file
    print(f"{len(_WORK)} parts to check with {args.workers} workers", file=sys.stderr)

    stats = []
    with multiprocessing.get_context("fork").Pool(args.workers) as pool:
        for i, rows in enumerate(pool.imap_unordered(work, range(len(_WORK)), chunksize=1), 1):
            stats.extend(rows)
            if i % 200 == 0:
                print(f"{i} of {len(_WORK)}", file=sys.stderr)
    frame = pd.DataFrame(stats)
    if args.stats:
        frame.to_csv(args.stats, index=False)
    if frame.empty:
        print("nothing to check")
        return 1
    sessions = nyse_sessions(min(frame["date"]), max(max(frame["date"]), date.today()))
    print(report(history_checks.summarize(frame, sessions)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
