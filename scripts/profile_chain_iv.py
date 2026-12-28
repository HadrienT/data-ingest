"""Where a day of `options-chain-history-iv` spends its time, on stored days.

    python scripts/profile_chain_iv.py days                    # stage by stage, a few days of each source
    python scripts/profile_chain_iv.py days --save old.pkl     # ...and keep their rows
    python scripts/profile_chain_iv.py days --against old.pkl  # ...and compare them with rows kept
    python scripts/profile_chain_iv.py scaling --workers 12 24 # a random sample of the history by n processes

No stored row changes: the days are read, computed, and written with the
source's own statements to temporary tables, which the session drops. These
start empty and have no WAL, so the real write is slower than what `write`
says. The stages are those of the process that runs the day:

- `read`: the chain, the closes, dividends and rates;
- `parity`: the lines C - P = DF F - DF K;
- `black`: the inversions of Black's formula;
- `tree`: the American options' trees, and the inversions between two of them
  since both run in one compiled loop;
- `other`: the rest of the computation, pandas mostly;
- `write`: the quotes, expiries, dividends and registry rows.

`scaling` runs the same days with each number of processes, started
beforehand, and extrapolates to the whole history.
"""

from __future__ import annotations

import argparse
import multiprocessing
import os
import pickle
import random
import resource
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import numpy as np
import psycopg

from data_ingest.config import dsn
from data_ingest.core.database import Database
from data_ingest.options import american, black, option_store, parity
from data_ingest.sources import options_chain_history_iv as hiv
from data_ingest.sources import options_chain_iv as iv

STAGES = ("read", "parity", "black", "tree", "other", "write")
MEMORY_LEFT_GB = 8.0


class _Temporary(Database):
    """One session whose temporary tables stand for the stored ones."""

    def __init__(self):
        super().__init__(dsn())
        self.conn = psycopg.connect(dsn())
        names = [hiv.EXPIRIES_TABLE, hiv.DIVIDENDS_TABLE, hiv.LOADS_TABLE]
        if option_store.store().writes_tables:
            names.append(hiv.OptionsChainHistoryIV.table.name)
        for name in names:
            self.conn.execute(f"CREATE TEMP TABLE {name} (LIKE {_SCHEMA}.{name} INCLUDING ALL)")
        self.conn.commit()

    @contextmanager
    def connect(self):
        yield self.conn
        self.conn.commit()


_SCHEMA = "options"
_times: Counter = Counter()
_db = None


def _timed(module, name: str, stage: str) -> None:
    function = getattr(module, name)

    def wrapper(*args, **kwargs):
        start = time.perf_counter()
        try:
            return function(*args, **kwargs)
        finally:
            _times[stage] += time.perf_counter() - start

    setattr(module, name, wrapper)


def _start(schema: str) -> None:
    """Of each process: its session, the clocks, and what is compiled once."""
    global _db, _SCHEMA
    _SCHEMA = schema
    _db = _Temporary()
    american.deamericanize([30.0], [700.0], [True], american.Carry(700.0, 0.04), 1.0)
    if hasattr(parity, "fit_quotes"):
        from data_ingest.options import _kernels
        _kernels.warm_up()
        _timed(parity, "fit_quotes", "parity")
        _timed(american, "deamericanize", "tree")
    else:  # until PR 152
        _timed(parity, "fit", "parity")
        _timed(american, "tree_prices", "tree")
    _timed(black, "implied_vol", "black")


def _ready(_) -> int:
    time.sleep(1.0)  # so that every process takes one of these
    return os.getpid()


def _day(item):
    """(times by stage, quotes read, rows computed)."""
    source, day = item
    _times.clear()
    start = time.perf_counter()
    inputs, loaded, curve_input = hiv.load_inputs(_db.conn, source, day, _SCHEMA)
    _db.conn.commit()
    read = time.perf_counter()
    quotes, pending = iv.compute(inputs)
    computed = time.perf_counter()
    writer = hiv.OptionsChainHistoryIV()
    writer.table = replace(writer.table, schema="pg_temp")
    if hasattr(writer, "write_day"):
        changes = {} if option_store.store().writes_files else None
        writer.write_day(_db.conn, source, quotes, pending, loaded, curve_input, changes)
        if changes:
            # A file of one day, where the real write has a month's days in each.
            with tempfile.TemporaryDirectory() as folder:
                option_store.replace_sessions(writer.table.name, source, changes, Path(folder))
        _db.conn.commit()
    elif not quotes.empty:  # until PR 152
        writer._pending = (source, pending, loaded, curve_input)
        _db.write(writer.table, quotes.assign(source=source), writer.write_mode, after_write=writer.after_write)
    end = time.perf_counter()
    times = dict(_times, read=read - start, write=end - computed)
    times["other"] = computed - read - sum(_times[s] for s in ("parity", "black", "tree"))
    return times, len(inputs.chain), quotes, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def _measure(item):
    times, read, quotes, memory = _day(item)
    return times, read, len(quotes), memory


def _stored(schema: str):
    with psycopg.connect(dsn()) as conn:
        rows = conn.execute(f"SELECT source, date, array_agg(ticker) FROM {schema}.{hiv.INPUT_LOADS_TABLE} "
                            "GROUP BY 1, 2 ORDER BY 1, 2").fetchall()
    return [(source, day) for source, day, tickers in rows if set(tickers) & set(hiv.SCOPE.get(source, ()))]


def _line(label: str, times: dict, *rest) -> str:
    total = sum(times.values())
    return "| " + " | ".join([label, f"{total:.2f}", *(f"{times.get(s, 0.0):.2f}" for s in STAGES), *map(str, rest)]) + " |"


def days(schema: str, save: str, against: str) -> None:
    """Near the start, the middle and the end of each source."""
    stored = _stored(schema)
    chosen = []
    for source in hiv.SCOPE:
        of_source = [item for item in stored if item[0] == source]
        chosen += [of_source[int(q * (len(of_source) - 1))] for q in (0.05, 0.5, 0.95)] if of_source else []
    print("| day | seconds | " + " | ".join(STAGES) + " | quotes read | rows | MB |\n" + "|---" * (len(STAGES) + 5) + "|")
    kept = {}
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(3, context, _start, (schema,)) as pool:
        for item, (times, read, quotes, memory) in zip(chosen, pool.map(_day, chosen)):
            print(_line(f"{item[0]} {item[1]}", times, read, len(quotes), round(memory)), flush=True)
            kept[item] = quotes
    if save:
        with open(save, "wb") as file:
            pickle.dump(kept, file)
    if against:
        with open(against, "rb") as file:
            _compare(pickle.load(file), kept)


def _compare(before: dict, after: dict) -> None:
    print("\n| column | rows compared | missing on one side only | largest gap |\n|---|---|---|---|")
    key = ["ticker", "expiry", "root", "option_type", "strike"]
    # A contract is a key, not a place: two queries give the same rows in another order.
    pairs = [tuple(f.sort_values(key, ignore_index=True) if len(f) else f for f in (before[item], after[item]))
             for item in before]
    for old, new in pairs:
        if len(old) != len(new) or len(old) and not (old[key].astype(str).to_numpy() == new[key].astype(str).to_numpy()).all():
            print("NOT THE SAME CONTRACTS")
            return
    pairs = [pair for pair in pairs if len(pair[0])]
    for column in pairs[0][0].columns if pairs else ():
        compared = lone = 0
        gap = 0.0
        for old, new in pairs:
            compared += len(old)
            if old[column].dtype.kind == "f":
                a, b = old[column].to_numpy(), new[column].to_numpy()
                lone += int((np.isnan(a) != np.isnan(b)).sum())
                gap = max(gap, np.nanmax(np.abs(a - b), initial=0.0))
            else:
                gap += int((old[column].astype(str) != new[column].astype(str)).sum())
        print(f"| {column} | {compared} | {lone} | {gap:.1e} |")


def _available_gb() -> float:
    with open("/proc/meminfo") as file:
        return next(int(line.split()[1]) for line in file if line.startswith("MemAvailable")) / 1024 ** 2


def scaling(schema: str, workers, count: int) -> None:
    stored = _stored(schema)
    sample = random.Random(0).sample(stored, min(count, len(stored)))
    print(f"{len(stored)} (source, day) stored, {len(sample)} drawn; seconds of one day, on average, by stage\n")
    print("| processes | seconds | " + " | ".join(STAGES) + " | elapsed s | whole history, h | MB a process | GB free |")
    print("|---" * (len(STAGES) + 6) + "|")
    for n in workers:
        free = _available_gb()
        if free - 0.5 * n < MEMORY_LEFT_GB:
            print(f"{n} processes: skipped, {free:.0f} GB of memory available")
            continue
        with ProcessPoolExecutor(n, multiprocessing.get_context("spawn"), _start, (schema,)) as pool:
            list(pool.map(_ready, range(n)))
            start = time.perf_counter()
            results = list(pool.map(_measure, sample))
            elapsed = time.perf_counter() - start
            free = _available_gb()
        mean = {s: float(np.mean([r[0].get(s, 0.0) for r in results])) for s in STAGES}
        print(_line(str(n), mean, f"{elapsed:.1f}", f"{elapsed / len(sample) * len(stored) / 3600:.2f}",
                    round(max(r[3] for r in results)), f"{free:.0f}"), flush=True)


def main(argv=None, schema: str = "options") -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("days")
    one.add_argument("--save", help="keep the rows in this file")
    one.add_argument("--against", help="compare with the rows kept in this file")
    many = commands.add_parser("scaling")
    many.add_argument("--workers", type=int, nargs="+", default=[12, 24])
    many.add_argument("--count", type=int, default=200, help="days drawn (200)")
    args = parser.parse_args(argv)
    if args.command == "days":
        days(schema, args.save, args.against)
    else:
        scaling(schema, args.workers, args.count)
    return 0


if __name__ == "__main__":
    sys.exit(main())
