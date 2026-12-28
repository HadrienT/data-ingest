"""The contract every ingestion source implements."""

from __future__ import annotations

import copy
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Iterator, Optional, Sequence

import pandas as pd

from .spec import Dataset, TableSpec, WriteMode

if TYPE_CHECKING:
    import psycopg

    from .database import Database


@dataclass(frozen=True)
class Window:
    """The period a run should fetch.

    `full` asks the source for its entire history, which is how a backfill is
    expressed without every source inventing its own flag.
    """

    start: Optional[date] = None
    end: Optional[date] = None
    full: bool = False

    @classmethod
    def recent(cls, days: int = 5) -> "Window":
        today = datetime.now(timezone.utc).date()
        return cls(start=today - timedelta(days=days), end=today)

    @classmethod
    def everything(cls) -> "Window":
        return cls(full=True)

    def __str__(self) -> str:
        if self.full:
            return "full history"
        return f"{self.start} to {self.end}"


class Source(ABC):
    """One dataset, fetched from one upstream provider.

    Adding a source means writing one of these and dropping it in the sources
    package; the engine handles DDL, staging, writing and scheduling from the
    declarations below.
    """

    #: Stable identifier used on the command line and in the run log.
    name: str

    #: Human-readable description, shown by `ingest list`.
    description: str = ""

    #: The table this source writes to.
    table: TableSpec

    #: How new rows relate to stored ones. See WriteMode.
    write_mode: WriteMode = WriteMode.UPSERT

    #: Cron expression for the routine run, consumed by the Airflow DAG that
    #: `airflow/dags/data_ingest_dags.py` generates for this source. None:
    #: a manual source, run by hand from the command line (`ingest run`),
    #: which gets no DAG, such as a loader of files that only exist on the
    #: host (`_chain_history.ChainHistoryLoader`).
    schedule: Optional[str] = "0 22 * * 1-5"

    #: The time zone `schedule` is read in (an IANA name). UTC by default; a
    #: source tied to a market's session can follow its clock across the
    #: daylight-saving changes instead.
    schedule_timezone: str = "UTC"

    #: How far back a routine (non-full) run should look. More than one day, so
    #: a missed run or a late upstream correction is picked up by the next one.
    lookback_days: int = 5

    #: The DATE column that says how far the table goes. When set, a routine
    #: run starts at the last date stored if that is older than the lookback:
    #: after a week with the machine off, the missed days are fetched rather
    #: than left as a hole no later run would look at. For sources whose
    #: `fetch` honours `window.start`; None keeps the plain lookback.
    catch_up_on: Optional[str] = None

    #: For a source computed from what other sources stored rather than
    #: fetched from upstream: their names. Its Airflow DAG then runs once
    #: every one of them has run, instead of on `schedule`, and `ingest run
    #: --all` runs it after them.
    inputs: Sequence[str] = ()

    #: Sources sharing a batch name run in one Airflow DAG, one after the
    #: other in one task, so in one process: what they download from the same
    #: upstream is downloaded once (see `sources/_yahoo_daily.py`). They share
    #: a schedule. None: a DAG of its own.
    batch: Optional[str] = None

    #: The datasets of this source whose last day `refdata.dataset_coverage`
    #: publishes (see `Dataset`). None: one dataset named after the source,
    #: over the whole table, dated by its default column (`coverage_column`);
    #: a source with no such column has none. An empty tuple opts out, for a
    #: table whose dates are not "how far the data goes" (a calendar a year
    #: ahead, a contract's validity).
    coverage: Optional[Sequence[Dataset]] = None

    #: A table of the same schema with one row per stored session (its date, and
    #: the columns a `Dataset` of this source filters on). When set, it answers
    #: how far the data goes, rather than `table`: that one may be very large,
    #: or kept outside Postgres (`options/option_store.py`).
    load_registry: Optional[str] = None

    #: The products `ingest run --product` can limit a run to, for a source
    #: whose upstream gives several at once: the rows of the others are then
    #: neither computed nor written. Empty: there is no such choice.
    products: Sequence[str] = ()

    def only(self, products: Sequence[str]) -> "Source":
        """This source limited to some of its `products`."""
        if not self.products:
            raise ValueError(f"{self.name} has no products to choose from")
        unknown = [p for p in products if p not in self.products]
        if unknown:
            raise ValueError(f"{self.name} has no product {', '.join(map(repr, unknown))}. "
                             f"Available: {', '.join(map(repr, self.products))}")
        limited = copy.copy(self)
        limited.products = tuple(p for p in self.products if p in products)
        return limited

    @abstractmethod
    def fetch(self, window: Window) -> pd.DataFrame:
        """Return rows for the window, with columns matching the table spec.

        Returning an empty DataFrame is a normal outcome (a holiday, nothing
        published yet) and must not raise.
        """

    def frames(self, db: "Database", window: Window) -> Iterator[pd.DataFrame]:
        """The frames a run writes, each in a transaction of its own.

        By default the one frame `fetch` returns. A source that reads the
        database (one with `inputs`), or whose history is too large for one
        frame, overrides this and yields its rows in parts, a day at a time
        for instance: a part is written before the next is computed.
        """
        yield self.fetch(window)

    def run(self, db: "Database", window: Window) -> Optional[int]:
        """A whole run by the source itself, which returns the rows it wrote;
        None, the default, to have the runner write what `frames` yields. For
        a source that writes from several processes at once
        (`options-chain-history-iv`)."""
        return None

    def plan(self, db: "Database", window: Window) -> str:
        """What a run over `window` would compute, read without writing:
        `ingest run --dry-run`, which passes a read-only `db`. By default
        only a source that computes stored days can say it
        (`days_to_compute`); one that fetches from upstream overrides this to
        fetch and compare with what is stored (`dtcc-swap-rates`)."""
        days_to_compute = getattr(self, "days_to_compute", None)
        if days_to_compute is None:
            raise ValueError(f"{self.name} fetches from upstream: it has no dry run")
        with db.connect() as conn:
            days = days_to_compute(conn, window)
        lines = [f"{self.name}: {len(days)} day(s) to compute over {window}"]
        lines += ["  " + " ".join(map(str, day)) if isinstance(day, tuple) else f"  {day}" for day in days]
        return "\n".join(lines)

    def ensure_companions(self, conn: "psycopg.Connection") -> None:
        """Create the tables this source maintains next to its own.

        Runs in the same transaction as the creation of `table`, on every run.
        Most sources have none.
        """

    def after_write(self, cur: "psycopg.Cursor", frame: pd.DataFrame) -> None:
        """Runs on the write's cursor, after the rows are inserted and before
        the commit, with the frame that was written.

        For state that must never disagree with the table, such as a registry
        of what was loaded: it commits or rolls back with the rows. Most
        sources need nothing here.
        """

    def stored_rows(self, db: "Database") -> Optional[int]:
        """How many rows of the table are this source's, from a record it
        keeps (a load registry), for `ingest status`; None, the default, to
        have them counted. For a source whose rows are a slice of a large
        shared table, which only a registry counts both exactly and
        cheaply."""
        return None

    @property
    def dated_table(self) -> TableSpec:
        """The table whose dates say how far the data goes."""
        return self.table if self.load_registry is None else replace(self.table, name=self.load_registry)

    def coverage_column(self) -> Optional[str]:
        """The DATE column that says how far the table goes: `catch_up_on`,
        else a primary-key column named `date`, else None. Not any DATE
        column: an S&P 500 entry date or a rating period's start says
        nothing about how recent the data is."""
        if self.catch_up_on:
            return self.catch_up_on
        types = {c.name: c.type for c in self.table.columns}
        return "date" if "date" in self.table.primary_key and types["date"] == "DATE" else None

    def datasets(self) -> list[Dataset]:
        """The datasets `refdata.dataset_coverage` lists for this source,
        each with its column resolved."""
        declared = self.coverage
        if declared is None:
            column = self.coverage_column()
            return [Dataset(self.name, column)] if column else []
        default = self.coverage_column()
        return [d if d.column else Dataset(d.name, default, d.where) for d in declared]

    def default_window(self) -> Window:
        return Window.recent(self.lookback_days)

    def __repr__(self) -> str:
        return f"<Source {self.name} -> {self.table.qualified} ({self.write_mode.value})>"
