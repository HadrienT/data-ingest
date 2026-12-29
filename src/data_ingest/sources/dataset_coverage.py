"""How far each dataset goes, in `refdata.dataset_coverage`: one row per
dataset, its last day.

quant-trading reads it before each trading day: every dataset a strategy
reads must cover the previous session, or the day stops (its
`DataIngestFreshness`, which selects `dataset, last_day`). A dataset it
names that has no row here fails closed too.

**What a dataset is.** By default, each source is one, named after it
(`sp500-prices`), dated by its `catch_up_on` column or else a primary-key
column named `date`; a source with neither has none. A source declares
others with `coverage` (`core/spec.py`, `Dataset`): a name, the date column,
and equalities that pick a slice of the table, so that one product of a table
holding several has a last day of its own, e.g.

    coverage = (Dataset("cme_settlements_es", where=(("root", "ES"),)),)

`coverage = ()` lists nothing, for a table whose dates are not how far the
data goes (the calendars, a year ahead; a contract's validity).

`last_day` is the latest date stored in the dataset: what was loaded, not
whether every row of that day is complete. It is NULL for a dataset whose
table does not exist yet. `computed_at` says when it was read: a row stops
moving when this source stops running, and a reader that needs to know
compares it with the clock.

Recomputed every hour, from the tables themselves. Upsert: a dataset no
longer declared keeps its last row, whose `last_day` then ages, which fails
closed.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Iterator

import pandas as pd
import psycopg
from psycopg import sql

from ..core.source import Source, Window
from ..core.spec import Column, Dataset, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.dataset_coverage")


def last_day(conn: psycopg.Connection, source: Source, dataset: Dataset):
    """The latest date of `dataset` in `source`'s table, None when the table
    does not exist or the slice is empty."""
    table = source.dated_table
    if conn.execute("SELECT to_regclass(%s)", (table.qualified,)).fetchone()[0] is None:
        return None
    where = sql.SQL("")
    if dataset.where:
        where = sql.SQL("WHERE ") + sql.SQL(" AND ").join(
            sql.SQL("{} = %s").format(sql.Identifier(c)) for c, _ in dataset.where
        )
    query = sql.SQL("SELECT MAX({})::date FROM {}.{} {}").format(
        sql.Identifier(dataset.column), sql.Identifier(table.schema), sql.Identifier(table.name), where
    )
    return conn.execute(query, [v for _, v in dataset.where]).fetchone()[0]


class DatasetCoverage(Source):
    name = "dataset-coverage"
    description = "Last day stored of every dataset, for the consumers' freshness checks (refdata)"
    write_mode = WriteMode.UPSERT
    schedule = "50 * * * *"
    lookback_days = 0

    table = TableSpec(
        schema="refdata",
        name="dataset_coverage",
        columns=(
            Column("dataset", "TEXT", nullable=False),
            Column("last_day", "DATE"),
            Column("source", "TEXT", nullable=False),
            Column("table_name", "TEXT", nullable=False),
            Column("date_column", "TEXT", nullable=False),
            Column("filter", "TEXT"),  # the slice, "root = ES"
            Column("computed_at", "TIMESTAMPTZ", nullable=False),
        ),
        primary_key=("dataset",),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        raise NotImplementedError("dataset-coverage reads the database: see frames")

    def frames(self, db, window: Window) -> Iterator[pd.DataFrame]:
        from ..registry import all_sources  # the registry imports this module

        rows, seen = [], {}
        now = datetime.now(timezone.utc)
        with db.connect() as conn:
            for source in all_sources():
                for dataset in source.datasets():
                    if dataset.name in seen:
                        raise ValueError(f"Dataset {dataset.name!r} declared by {seen[dataset.name]} and {source.name}")
                    seen[dataset.name] = source.name
                    rows.append({
                        "dataset": dataset.name,
                        "last_day": last_day(conn, source, dataset),
                        "source": source.name,
                        "table_name": source.table.qualified,
                        "date_column": dataset.column,
                        "filter": " AND ".join(f"{c} = {v}" for c, v in dataset.where) or None,
                        "computed_at": now,
                    })
        logger.info("%s: %d datasets", self.name, len(rows))
        yield pd.DataFrame(rows, columns=self.table.column_names)
