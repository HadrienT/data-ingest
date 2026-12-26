"""Single-name credit default swap trades published by DTCC's swap data
repository: every issuer, every message of the day, as reported.

CDS spreads by issuer are not published for free; the trades are. The SEC's
public dissemination rule covers single-name CDS, and DTCC publishes them in
one cumulative file per UTC day (`SEC_CREDITS` of `_dtcc_common`), 500 to 3,000
messages on a weekday: reference entity, maturity, coupon, upfront payment and, on
some rows, the spread. No counterparty, and no side: who bought protection is
not said.

Rows are stored raw, as `dtcc-swaptions` and `dtcc-fx-options` do: turning
them into a spread curve is the consumer's job (it takes a discount curve and
a hazard-rate model), and so are the rules it takes. The ones found on the
files of 2026-11-11 to 2026-12-25 (`scripts/measure_cds_coverage.py` prints
the counts):

- **Keep `action_type = 'NEWT'` and `event_type = 'TRAD'`** for prices:
  terminations, novations and amendments are messages about an older trade. A
  correction (`CORR`) or a cancellation (`EROR`) points to the message it
  replaces through `original_dissemination_id`; one new trade in eight was
  corrected or cancelled within the period.
- **Most trades have no spread, but a coupon and an upfront.** A CDS trades
  with a fixed `coupon` (1 % or 5 %) and `upfront` settles the difference with
  the market spread. `upfront` includes the coupon accrued since the last
  payment date and **has no sign**: it does not say whether the spread is
  above or below the coupon. Another trade of the entity settles that.
- **On a capped row, `upfront` goes with the capped notional**: size is
  published up to 5 million dollars (`notional_capped`), and the upfront is in
  proportion, unlike the premium of `dtcc-swaptions`. So upfront / notional is
  usable there too. Checked against the rows that carry a spread as well: true
  of most, not of all, a few upfronts exceed their notional. Check the range.
- **`spread` is in the unit `spread_notation` names**: 3 a decimal (0.0065 is
  65 bp), 4 basis points, 1 an amount of money. Some rows say 3 and give basis
  points (60.56) or a price: check the range. The rows of `platform` "GSBS" and
  "TPSB" are the consistent ones. `coupon` has the same defect: a few rows say
  1 for 1 %.
- **An entity has several identifiers.** `underlier_id` is a RED code, a bond's
  ISIN, an LEI or a placeholder ("XSSNRREFOBL0": any senior bond), as the
  reporter chose. `red_entity`, the first six characters of the RED code when
  there is one, names the reference entity (3B955H is Goldman Sachs). For the
  others, `upi` links them: rows with the same `upi` normally have the same
  underlier, so a row with a RED code names the rest. **Only through a `upi`
  whose coded rows agree**: a few (11 of 1,714) carry several entities, two of
  them catch-alls for 17 and 32 issuers. Names are free text.
- **The seniority is at the end of `product`** ("Sr" senior, "Sub" and "Jr"
  subordinated). A product without one ("NA/CDS Corp SN") is mostly a
  financing trade on a loan or a structured bond, with a spread over a floating
  rate: not a CDS on an issuer.
- **One trade can be several rows**, reported by two parties under two
  identifiers: same execution time, `upi`, maturity and upfront.
- **Standard maturities** are 20 June and 20 December; five years is the liquid
  one.

Indices, index tranches, baskets and total return swaps are left out.

Key: `dissemination_id`, DTCC's identifier of the message. UPSERT, a day at a
time. A file is published once its UTC day is over.

Old files leave the free archive as the other DTCC ones do (see
`_dtcc_common`), but later: on 2026-12-26 the one of 2024-09-02 could still be
read and the one of 2024-09-01 was in cold storage. `--full` asks for 740 days
only; give `--since` to reach further.

**Not scheduled yet** (`schedule = None`): it gets no DAG and `ingest run
--all` skips it. `ingest run dtcc-cds-trades --since D --dry-run` shows what a
run would write.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Dict, Iterable, Iterator, List, Optional

import pandas as pd
from psycopg import sql

from . import _dtcc_common as dtcc
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

if TYPE_CHECKING:
    from ..core.database import Database

logger = logging.getLogger("data_ingest.dtcc")

#: "NA/CDS Corp SN Sr", "NA/CDS Sov SN Sr", "NA/Cr Sw SN CDS Corp Ph", "CR
#: SWP/SN CDS CORP AUCT": a credit default swap (CDS) on a single name (SN).
_CDS = re.compile(r"\bCDS\b")
_SINGLE_NAME = re.compile(r"\bSN\b")
_RED = re.compile(r"[0-9A-Z]{6}(?:[0-9A-Z]{3})?")

#: Without these columns the file has changed shape, and reading on would
#: store rows with the price or the name missing.
_REQUIRED = ("Dissemination Identifier", "Action type", "Event type", "Execution Timestamp", "Expiration Date",
             "Notional amount-Leg 1", "Fixed rate-Leg 1", "Spread-Leg 1", "Other payment type",
             "Other payment amount", "Underlier ID-Leg 1", "Underlier ID source-Leg 1", "UPI FISN",
             "Unique Product Identifier")


def is_single_name_cds(product: str) -> bool:
    return bool(_CDS.search(product) and _SINGLE_NAME.search(product))


def red_entity(identifiers: Optional[str], sources: Optional[str]) -> Optional[str]:
    """The six-character RED code of the reference entity, from the identifiers
    of the underlier and their kinds, two lists separated by ";" in the same
    order. A nine-character code is the entity's six and its reference
    obligation's three. None without a RED code, or when the kinds do not say
    which identifier is one."""
    ids = [part.strip() for part in (identifiers or "").split(";")]
    kinds = [part.strip() for part in (sources or "").split(";")]
    if len(kinds) == 1:
        kinds *= len(ids)
    if len(ids) != len(kinds):
        return None
    entities = {i[:6] for i, kind in zip(ids, kinds) if kind == "REDID" and _RED.fullmatch(i)}
    return entities.pop() if len(entities) == 1 else None


def _upfront(record: dtcc.Record) -> tuple:
    """(amount, currency) of the upfront payment (type UFRO) of a row, whose
    payments are lists separated by ";". (None, None) unless there is exactly
    one: the raw lists are stored beside it."""
    kinds, amounts, currencies = ([part.strip() for part in (record.get(column) or "").split(";")] for column in (
        "Other payment type", "Other payment amount", "Other payment currency"))
    if kinds.count("UFRO") != 1 or len(amounts) != len(kinds):
        return None, None
    at = kinds.index("UFRO")
    return dtcc.number(amounts[at]), dtcc.text(currencies[at]) if len(currencies) == len(kinds) else None


def parse_cds_trades(records: Iterable[dtcc.Record], report_date: date) -> List[tuple]:
    """One row per single-name CDS message of the file, in the table's column
    order. Rows without a dissemination identifier are dropped: they cannot be
    keyed."""
    rows = []
    for position, record in enumerate(records):
        if position == 0:
            absent = [column for column in _REQUIRED if column not in record]
            if absent:
                raise ValueError(f"DTCC's SEC credit file of {report_date} has no column {', '.join(absent)}")
        product = (record.get("UPI FISN") or "").strip()
        dissemination_id = dtcc.text(record.get("Dissemination Identifier"))
        if dissemination_id is None or not is_single_name_cds(product):
            continue
        notional = record.get("Notional amount-Leg 1")
        identifiers, kinds = record.get("Underlier ID-Leg 1"), record.get("Underlier ID source-Leg 1")
        rows.append(
            (
                dissemination_id,
                dtcc.text(record.get("Original Dissemination Identifier")),
                report_date,
                dtcc.text(record.get("Action type")),
                dtcc.text(record.get("Event type")),
                dtcc.timestamp(record.get("Event timestamp")),
                dtcc.timestamp(record.get("Execution Timestamp")),
                product,
                dtcc.text(record.get("Unique Product Identifier")),
                red_entity(identifiers, kinds),
                dtcc.text(identifiers),
                dtcc.text(kinds),
                dtcc.text(record.get("UPI Underlier Name")),
                dtcc.text(record.get("Underlying Asset Name")),
                dtcc.iso_date(record.get("Effective Date")),
                dtcc.iso_date(record.get("Expiration Date")),
                dtcc.number(notional),
                dtcc.text(record.get("Notional currency-Leg 1")),
                dtcc.is_capped(notional),
                dtcc.number(record.get("Fixed rate-Leg 1")),
                dtcc.number(record.get("Fixed rate-Leg 2")),
                dtcc.number(record.get("Spread-Leg 1")),
                dtcc.text(record.get("Spread notation-Leg 1")),
                dtcc.number(record.get("Spread-Leg 2")),
                dtcc.text(record.get("Spread notation-Leg 2")),
                *_upfront(record),
                dtcc.text(record.get("Other payment type")),
                dtcc.text(record.get("Other payment amount")),
                dtcc.text(record.get("Other payment currency")),
                dtcc.text(record.get("Cleared")),
                dtcc.text(record.get("Platform identifier")),
                dtcc.boolean(record.get("Package indicator")),
                dtcc.boolean(record.get("Non-standardized term indicator")),
            )
        )
    return rows


@dataclass
class _DaysRead:
    """The days of a run: rows per file, and why the others have none."""

    rows: Dict[date, int] = field(default_factory=dict)
    no_file: Dict[date, str] = field(default_factory=dict)

    def lines(self) -> List[str]:
        return [f"{len(self.rows) + len(self.no_file)} day(s) read: {len(self.rows)} with a file, "
                f"{len(self.no_file)} without",
                *(f"  no file: {day} ({day:%a}), {reason}" for day, reason in self.no_file.items())]

    def check(self) -> None:
        """Fails when no past weekday of the run had a file: an upstream that
        refuses everything, not a run with nothing to write. Holidays have a
        file too. Yesterday's may not be published yet."""
        published_by = datetime.now(timezone.utc).date() - timedelta(days=2)
        missing = [day for day in self.no_file if day.weekday() < 5 and day <= published_by]
        if missing and not any(day.weekday() < 5 for day in self.rows):
            raise RuntimeError(f"no file for any of the {len(missing)} past weekday(s) from {missing[0]} to "
                               f"{missing[-1]}; the last one: {self.no_file[missing[-1]]}")


class DtccCdsTrades(Source):
    name = "dtcc-cds-trades"
    description = "Single-name CDS trades (entity, maturity, coupon, upfront, spread) from DTCC's public dissemination"
    write_mode = WriteMode.UPSERT
    # Manual until the maintainer turns it on. With the other DTCC sources, it
    # would be "45 5 * * *": the file of a UTC day is published after midnight.
    schedule = None
    lookback_days = 7

    table = TableSpec(
        schema="credit",
        name="dtcc_cds_trades",
        columns=(
            Column("dissemination_id", "TEXT", nullable=False),
            Column("original_dissemination_id", "TEXT"),
            Column("report_date", "DATE", nullable=False),
            Column("action_type", "TEXT"),
            Column("event_type", "TEXT"),
            Column("event_timestamp", "TIMESTAMPTZ"),
            Column("execution_timestamp", "TIMESTAMPTZ"),
            Column("product", "TEXT", nullable=False),
            Column("upi", "TEXT"),
            Column("red_entity", "TEXT"),
            Column("underlier_id", "TEXT"),
            Column("underlier_id_source", "TEXT"),
            Column("underlier_name", "TEXT"),
            Column("asset_name", "TEXT"),
            Column("effective_date", "DATE"),
            Column("maturity", "DATE"),
            Column("notional", "DOUBLE PRECISION"),
            Column("currency", "TEXT"),
            Column("notional_capped", "BOOLEAN", nullable=False),
            Column("coupon", "DOUBLE PRECISION"),
            Column("coupon_leg2", "DOUBLE PRECISION"),
            Column("spread", "DOUBLE PRECISION"),
            Column("spread_notation", "TEXT"),
            Column("spread_leg2", "DOUBLE PRECISION"),
            Column("spread_notation_leg2", "TEXT"),
            Column("upfront", "DOUBLE PRECISION"),
            Column("upfront_currency", "TEXT"),
            Column("payment_types", "TEXT"),
            Column("payment_amounts", "TEXT"),
            Column("payment_currencies", "TEXT"),
            Column("cleared", "TEXT"),
            Column("platform", "TEXT"),
            Column("package", "BOOLEAN"),
            Column("non_standard", "BOOLEAN"),
        ),
        primary_key=("dissemination_id",),
        indexes=(("report_date",), ("red_entity", "maturity"), ("upi",)),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        # A message published again on a later day keeps its identifier: the
        # latest file wins.
        frames = list(self._read(window, _DaysRead()))
        frame = pd.concat(frames) if frames else self._frame([])
        return frame.drop_duplicates(subset=["dissemination_id"], keep="last")

    def frames(self, db: "Database", window: Window) -> Iterator[pd.DataFrame]:
        """A day at a time, oldest first: a run that stops half-way keeps the
        days it wrote."""
        read = _DaysRead()
        yield from self._read(window, read)
        for line in read.lines():
            logger.info("[%s] %s", self.name, line)
        read.check()

    def plan(self, db: "Database", window: Window) -> str:
        """Downloads and parses the window like a run, and says what it would
        write, in counts: no trade is printed."""
        read = _DaysRead()
        frames = list(self._read(window, read))
        read.check()
        rows = pd.concat(frames) if frames else self._frame([])
        rows = rows.drop_duplicates(subset=["dissemination_id"], keep="last")
        new = rows[(rows["action_type"] == "NEWT") & (rows["event_type"] == "TRAD")]
        spread, upfront = new["spread"].notna(), new["upfront"].notna()
        stored = self._stored(db, list(rows["dissemination_id"]))
        actions = ", ".join(f"{action} {n}" for action, n in Counter(rows["action_type"]).most_common())
        return "\n".join([
            f"{self.name}: dry run over {window}, nothing written",
            *read.lines(),
            f"{len(rows)} message(s) for {self.table.qualified}, {stored} of them already stored ({actions})",
            f"{len(new)} new trades: {int((spread & upfront).sum())} with a spread and an upfront, "
            f"{int((spread & ~upfront).sum())} with a spread only, {int((~spread & upfront).sum())} with an upfront "
            f"only, {int((~spread & ~upfront).sum())} with neither",
            f"{int(new['notional_capped'].sum())} new trades have a capped notional; {int(new['red_entity'].notna().sum())} "
            f"have a RED code, of {new['red_entity'].nunique()} entities",
        ])

    def _stored(self, db: "Database", ids: List[str]) -> int:
        """How many of these messages the table holds."""
        if not ids or not db.table_exists(self.table):
            return 0
        query = sql.SQL("SELECT COUNT(*) FROM {}.{} WHERE dissemination_id = ANY(%s)").format(
            sql.Identifier(self.table.schema), sql.Identifier(self.table.name))
        with db.connect() as conn:
            return conn.execute(query, (ids,)).fetchone()[0]

    def _read(self, window: Window, read: _DaysRead) -> Iterator[pd.DataFrame]:
        """One frame per day that has a file; every day is noted in `read`."""
        days = list(dtcc.window_days(window))
        if not days:
            raise ValueError(f"{self.name}: no day to read from {window}, DTCC's files are of past days")
        for day in days:
            records = dtcc.fetch_day(day, dtcc.SEC_CREDITS)
            if records is None:
                read.no_file[day] = dtcc.missing_reason(day, dtcc.SEC_CREDITS)
                # In cold storage, the day is lost; not published is the
                # normal answer for today's.
                archived = dtcc.is_archived(day, dtcc.SEC_CREDITS)
                logger.log(logging.WARNING if archived else logging.INFO, "[%s] %s: no file, %s", self.name, day,
                           read.no_file[day])
                continue
            rows = parse_cds_trades(records, day)
            read.rows[day] = len(rows)
            logger.info("[%s] %s: %d single-name CDS messages of %d", self.name, day, len(rows), len(records))
            yield self._frame(rows).drop_duplicates(subset=["dissemination_id"], keep="last")

    def _frame(self, rows: List[tuple]) -> pd.DataFrame:
        # dtype=object: None stays None (not NaN) and booleans stay booleans,
        # which is what COPY needs for the nullable DATE and BOOLEAN columns.
        return pd.DataFrame(rows, columns=self.table.column_names, dtype=object)
