"""Scan the stored option chains for strikes no listed contract can have (#124).

Reads the database (and the Parquet files when `OPTION_STORE` reads them), in read-only transactions, and prints counts and
strike ranges, no price: the output can go in an issue. The rule is
`data_ingest/options/strikes.py`.

    python scripts/check_strike_grid.py                      # every table (PG* variables)
    python scripts/check_strike_grid.py --table options.chain_history --ticker SPY
    python scripts/check_strike_grid.py --since 2024-07-09 --until 2024-07-09 --files

For each of `options.chain_history`, `options.chain_snapshot` and the implied
vols computed from them:

1. the rows scanned and the rows off the grid, per source and ticker;
2. each session with rows off the grid: how many, from which strike to which
   and, for the implied vols, the method version, how many rows pass the
   recommended filter (`flags & 247 = 0`: 0 once the session is recomputed) and
   how many carry `off_grid_strike`;
3. for the ETFs and stocks, whose strikes only have to be writable in an OSI
   symbol, the rows that are not multiples of 0.50, per year: what a tighter
   rule would flag. Adjusted contracts are among them, so this is a
   measurement, not a list of errors.

`--files` then reads the vendor's files of the sessions found in
`options.chain_history` through their loaders (THETADATA_DIR, OPTIONSDX_DIR,
OPTIONS_DATASET_HIST_DIR) and counts the rows off the grid there: as many as
stored means that the vendor's file is corrupt, none that our load is.

One query at a time, one (source, ticker, year) each, without parallel
workers. Exits 1 when a strike off the grid is found.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from typing import List, Optional, Sequence, Tuple

import pandas as pd
import psycopg
from psycopg import sql

from data_ingest.config import dsn
from data_ingest.options import option_files, option_store, strikes
from data_ingest.sources.options_chain_iv import Flag

#: table -> (has a source column, has flags)
TABLES = {
    "options.chain_history": (True, False),
    "options.chain_history_iv": (True, True),
    "options.chain_snapshot": (False, False),
    "options.chain_iv": (False, True),
}
#: The recommended filter of docs/sources.md.
RECOMMENDED = int(Flag.NO_BID | Flag.WIDE_SPREAD | Flag.BELOW_TWO_TICKS | Flag.PARITY_OUTLIER
                  | Flag.EXPIRY_REJECTED | Flag.IV_FAILED | Flag.NOT_OTM)
#: The step an unruled ticker's strikes are compared with (report 3).
MEASURED_STEP = 0.5
COLUMNS = ["source", "ticker", "date", "rows", "off", "low", "high", "off_step", "passing", "flagged", "version"]


def _step() -> sql.Composable:
    """`strikes.grid(root)` in SQL."""
    cases = [sql.SQL("WHEN root = {} THEN {}").format(sql.Literal(root), sql.Literal(step))
             for root, step in strikes.GRIDS.items()]
    return sql.SQL("CASE {} ELSE {} END").format(sql.SQL(" ").join(cases), sql.Literal(strikes.OSI_GRID))


def off_grid_sql() -> sql.Composable:
    """`strikes.off_grid` in SQL, on the columns `root` and `strike`."""
    return sql.SQL(
        "(NOT (strike > 0 AND strike < {limit} AND abs(strike - round(strike / ({step})) * ({step})) <= {tol}))"
    ).format(limit=sql.Literal(strikes.OSI_LIMIT), step=_step(), tol=sql.Literal(strikes.TOLERANCE))


def _qualified(table: str) -> sql.Composable:
    return sql.SQL(".").join(map(sql.Identifier, table.split(".")))


def _exists(conn: psycopg.Connection, table: str) -> bool:
    return conn.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0] is not None


def parts(conn: psycopg.Connection, table: str, by_source: bool, tickers: Optional[Sequence[str]], since: date,
          until: date) -> List[Tuple[Optional[str], str, int]]:
    """The (source, ticker, year) to scan, from the table's load registry."""
    source = sql.SQL("source") if by_source else sql.SQL("NULL::text")
    rows = conn.execute(
        sql.SQL("SELECT DISTINCT {source}, ticker, extract(year FROM date)::int FROM {loads} "
                "WHERE date BETWEEN %s AND %s AND (%s::text[] IS NULL OR ticker = ANY(%s)) ORDER BY 1, 2, 3").format(
            source=source, loads=_qualified(f"{table}_loads")),
        (since, until, tickers, tickers)).fetchall()
    return [tuple(r) for r in rows]


def _scan_files(conn: psycopg.Connection, schema: str, name: str, source: str, ticker: str, first: date, last: date,
                flags: bool) -> List[tuple]:
    """What `scan`'s query returns, for the rows kept in Parquet files, a month at a time."""
    out = []
    columns = ["date", "root", "strike", *(["flags", "method_version"] if flags else [])]
    registry = option_store.registry(conn, name, source, ticker, first, last, schema)
    for _, rows in option_files.months(option_store.root(), name, source, ticker, first, last, registry, columns):
        frame = rows.to_pandas()
        strike = frame["strike"]
        frame["off"] = strikes.off_grid_rows(frame)
        frame["off_step"] = (strike - (strike / MEASURED_STEP).round() * MEASURED_STEP).abs() > strikes.TOLERANCE
        for day, g in frame.groupby("date", sort=True):
            off = g.loc[g["off"], "strike"]
            of_flags = (int((g["off"] & (g["flags"] & RECOMMENDED == 0)).sum()),
                        int((g["flags"] & int(Flag.OFF_GRID_STRIKE) != 0).sum()),
                        int(g["method_version"].max())) if flags else (None, None, None)
            out.append((day, len(g), len(off), off.min() if len(off) else None, off.max() if len(off) else None,
                        int(g["off_step"].sum()), *of_flags))
    return out


def scan(conn: psycopg.Connection, table: str, tickers: Optional[Sequence[str]] = None, since: date = date.min,
         until: date = date.max, has: Optional[Tuple[bool, bool]] = None) -> pd.DataFrame:
    """One row per (source, ticker, session) of `table`."""
    by_source, flags = has or TABLES[table]
    off = off_grid_sql()
    flag_columns = sql.SQL(
        "count(*) FILTER (WHERE {off} AND flags & {mask} = 0), count(*) FILTER (WHERE flags & {bit} <> 0), "
        "max(method_version)").format(off=off, mask=sql.Literal(RECOMMENDED),
                                      bit=sql.Literal(int(Flag.OFF_GRID_STRIKE))
                                      ) if flags else sql.SQL("NULL::bigint, NULL::bigint, NULL::int")
    query = sql.SQL(
        "SELECT date, count(*), count(*) FILTER (WHERE {off}), min(strike) FILTER (WHERE {off}), "
        "max(strike) FILTER (WHERE {off}), "
        "count(*) FILTER (WHERE abs(strike - round(strike / {step}) * {step}) > {tol}), {flag_columns} "
        "FROM {table} WHERE {source} ticker = %(ticker)s AND date BETWEEN %(first)s AND %(last)s "
        "GROUP BY date ORDER BY date"
    ).format(off=off, step=sql.Literal(MEASURED_STEP), tol=sql.Literal(strikes.TOLERANCE), flag_columns=flag_columns,
             table=_qualified(table), source=sql.SQL("source = %(source)s AND") if by_source else sql.SQL(""))
    schema, name = table.split(".")
    in_files = name in option_files.TABLES and option_store.store().reads_files
    out = []
    for source, ticker, year in parts(conn, table, by_source, list(tickers) if tickers else None, since, until):
        first, last = max(since, date(year, 1, 1)), min(until, date(year, 12, 31))
        for row in (_scan_files(conn, schema, name, source, ticker, first, last, flags) if in_files
                    else conn.execute(query, dict(source=source, ticker=ticker, first=first, last=last))):
            out.append((source or "", ticker, *row))
        print(f"{table} {source or ''} {ticker} {year} read", file=sys.stderr)
    return pd.DataFrame(out, columns=COLUMNS)


def report(table: str, found: pd.DataFrame, flags: bool) -> str:
    lines = [f"### {table}", ""]
    if found.empty:
        return "\n".join([*lines, "No row.", ""])
    lines += ["| Source | Ticker | Sessions | Rows | Sessions with a strike off the grid | Rows off the grid |",
              "|---|---|---|---|---|---|"]
    for (source, ticker), g in found.groupby(["source", "ticker"], sort=True):
        lines.append(f"| {source} | {ticker} | {len(g):,} | {g['rows'].sum():,} | {(g['off'] > 0).sum():,} | "
                     f"{g['off'].sum():,} |")
    bad = found[found["off"] > 0]
    if not bad.empty:
        extra = " Pass `flags & %d = 0` | Flagged `off_grid_strike` | Method |" % RECOMMENDED if flags else ""
        lines += ["", "| Source | Ticker | Session | Rows | Off the grid | Lowest | Highest |" + extra,
                  "|---|---|---|---|---|---|---|" + ("---|---|---|" if flags else "")]
        for r in bad.itertuples():
            line = (f"| {r.source} | {r.ticker} | {r.date} | {r.rows:,} | {r.off:,} | {r.low:,.3f} | {r.high:,.3f} |")
            lines.append(line + (f" {r.passing:,} | {r.flagged:,} | {r.version} |" if flags else ""))
    # A table of implied vols has the strikes of its input: measured once.
    unruled = found[[strikes.grid(t.lstrip("^")) is None for t in found["ticker"]]] if not flags else found.iloc[:0]
    unruled = unruled[unruled["off_step"] > 0]
    if not unruled.empty:
        lines += ["", f"Tickers without a grid: strikes that are not multiples of {MEASURED_STEP}.", "",
                  "| Source | Ticker | Year | Sessions | Rows |", "|---|---|---|---|---|"]
        years = unruled.assign(year=[d.year for d in unruled["date"]])
        for (source, ticker, year), g in years.groupby(["source", "ticker", "year"], sort=True):
            lines.append(f"| {source} | {ticker} | {year} | {len(g):,} | {g['off_step'].sum():,} |")
    return "\n".join([*lines, ""])


def _loaders() -> dict:
    from data_ingest.sources.chain_history_github_mirror import ChainHistoryGitHubMirror
    from data_ingest.sources.chain_history_optionsdx import ChainHistoryOptionsDX
    from data_ingest.sources.chain_history_thetadata import ChainHistoryThetaData

    return {"thetadata": ChainHistoryThetaData, "optionsdx": ChainHistoryOptionsDX,
            "github-mirror": ChainHistoryGitHubMirror}


def in_files(bad: pd.DataFrame, loaders: Optional[dict] = None) -> str:
    """The rows off the grid of the sessions `bad` in the vendor's files."""
    loaders = loaders or _loaders()
    lines = ["### The vendors' files", "",
             "| Source | Ticker | Session | Off the grid, stored | Off the grid, in the file | Rows in the file |",
             "|---|---|---|---|---|---|"]
    for source, sessions in bad.groupby("source", sort=True):
        wanted = {(r.date, r.ticker): r.off for r in sessions.itertuples()}
        counts: dict = {}
        for unit in loaders[source]().units():
            if not any(unit.first <= day <= unit.last for day, _ in wanted):
                continue
            frame = unit.read()
            if frame.empty:
                continue
            for (day, ticker), rows in frame.groupby(["date", "ticker"]):
                if (day, ticker) in wanted:
                    counts[day, ticker] = (int(strikes.off_grid_rows(rows).sum()), len(rows))
        for (day, ticker), stored in wanted.items():
            off, total = counts.get((day, ticker), (None, None))
            lines.append(f"| {source} | {ticker} | {day} | {stored:,} | "
                         + ("no file | |" if off is None else f"{off:,} | {total:,} |"))
    return "\n".join([*lines, ""])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--table", action="append", choices=list(TABLES), help="default: all")
    parser.add_argument("--ticker", action="append", help="default: every ticker of the table")
    parser.add_argument("--since", type=date.fromisoformat, default=date.min)
    parser.add_argument("--until", type=date.fromisoformat, default=date.max)
    parser.add_argument("--files", action="store_true", help="also count in the vendors' files of the sessions found")
    args = parser.parse_args(argv)

    bad_history, found_any = pd.DataFrame(columns=COLUMNS), False
    # Autocommit: a transaction per query, none held open over the whole scan.
    with psycopg.connect(dsn(), autocommit=True) as conn:
        conn.execute("SET default_transaction_read_only = on")
        conn.execute("SET max_parallel_workers_per_gather = 0")
        for table in args.table or list(TABLES):
            kept_in_files = table.split(".")[1] in option_files.TABLES and option_store.store().reads_files
            if not ((kept_in_files or _exists(conn, table)) and _exists(conn, f"{table}_loads")):
                print(f"### {table}\n\nNot in this database.\n")
                continue
            found = scan(conn, table, args.ticker, args.since, args.until)
            print(report(table, found, TABLES[table][1]), flush=True)
            bad = found[found["off"] > 0]
            found_any = found_any or not bad.empty
            if table == "options.chain_history":
                bad_history = bad
    if args.files and not bad_history.empty:
        print(in_files(bad_history))
    return 1 if found_any else 0


if __name__ == "__main__":
    sys.exit(main())
