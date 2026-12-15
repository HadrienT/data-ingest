"""What trading each recorded pair cost, per UTC day: quoted and effective
spreads and the traded amount, computed from the capture's day files.

For quant-modeling's backtests of a crypto pair (data-ingest#21): the cost
they declare comes from the market that was recorded, not from a guess. The
capture files are not reachable from quant-modeling's container, so what it
reads has to be in Postgres; and it computes no spread itself, the measures
being `quant-microstructure`'s. Their definitions, and why this replays the
files rather than reading `microstructure.bars_1m`, are in
`capture/costs.py`.

One row per (venue, pair, day), for the days that are over only: a day in
progress would read as a whole one. The proportional cost to declare to a
backtest is `effective_half_spread_rel`, paid on each side of a round trip.

Columns:

- `events`, `gaps`: the events of the day and the holes of the feed in it;
  `quoted_seconds`: the time the book was known, two-sided and not crossed,
  of the 86,400 seconds of the day. A day with many holes or few quoted
  seconds measures less of the day than it says.
- `quoted_spread_mean`, `quoted_spread_median`: the quoted spread weighted by
  the time it held, in the quote currency; `quoted_spread_rel_mean` the same
  as a fraction of the mid.
- `trades` (aggressive orders), `fills` (resting orders they hit), `volume`
  (base currency) and `notional`, the traded amount in the quote currency.
- `effective_half_spread`, in the quote currency, and
  `effective_half_spread_rel`, a fraction of the mid: averaged over
  `effective_trades`, the trades that had a quote before them.

The rows outlive the files: when the oldest days are removed to make room
(`capture/housekeeping.py`), their costs stay, like their bars. A day is
measured once it is over, so this runs once a day; replaying one takes about
2.5 µs an event, some 30 seconds for the 11.7 million of a BTC/USD day.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from pathlib import Path
from typing import List, Optional

import pandas as pd

from ..capture.costs import COLUMNS, day_costs
from ..capture.files import events_file, stem_of
from ..config import CAPTURE_DIR
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.microstructure_costs")


def scan(root: Path, since: Optional[date], today: date) -> List[tuple]:
    """The costs of every recorded day from `since` to the day before
    `today` whose events are still there."""
    rows: List[tuple] = []
    for path in sorted(root.glob("*/*/*.json")):
        try:
            sidecar = json.loads(path.read_text())
            day = date.fromisoformat(sidecar["day"])
            if day >= today or (since is not None and day < since):
                continue
            events = events_file(stem_of(path))
            if events is None:
                continue
            costs = day_costs(events, day, sidecar["price_decimals"], sidecar["qty_decimals"])
        except (OSError, EOFError, ValueError, KeyError) as exc:
            # Read while the capture was compressing it, or not a sidecar.
            logger.warning("Skipping %s: %s", path, exc)
            continue
        rows.append((sidecar["venue"], sidecar["pair"], day, *costs))
    return rows


class MicrostructureCosts(Source):
    name = "microstructure-costs"
    description = "Daily quoted and effective spreads and traded amount of the recorded order books"
    write_mode = WriteMode.UPSERT
    # After midnight UTC, once the day just over has been compressed
    # (the capture does it as soon as the next day starts).
    schedule = "40 0 * * *"
    lookback_days = 2
    catch_up_on = "date"

    table = TableSpec(
        schema="microstructure",
        name="daily_costs",
        columns=(
            Column("venue", "TEXT", nullable=False),
            Column("pair", "TEXT", nullable=False),
            Column("date", "DATE", nullable=False),
            Column("events", "BIGINT", nullable=False),
            Column("gaps", "BIGINT", nullable=False),
            Column("quoted_seconds", "DOUBLE PRECISION", nullable=False),
            Column("quoted_spread_mean", "DOUBLE PRECISION"),
            Column("quoted_spread_median", "DOUBLE PRECISION"),
            Column("quoted_spread_rel_mean", "DOUBLE PRECISION"),
            Column("trades", "BIGINT", nullable=False),
            Column("fills", "BIGINT", nullable=False),
            Column("volume", "DOUBLE PRECISION", nullable=False),
            Column("notional", "DOUBLE PRECISION", nullable=False),
            Column("effective_trades", "BIGINT", nullable=False),
            Column("effective_half_spread", "DOUBLE PRECISION"),
            Column("effective_half_spread_rel", "DOUBLE PRECISION"),
        ),
        primary_key=("venue", "pair", "date"),
        indexes=(("date",),),
    )

    def fetch(self, window: Window, today: Optional[date] = None) -> pd.DataFrame:
        today = today or datetime.now(timezone.utc).date()
        since = None if window.full else window.start
        # dtype=object: None stays None (not NaN) and integers stay integers,
        # which is what COPY needs for the nullable columns.
        return pd.DataFrame(scan(CAPTURE_DIR, since, today), columns=self.table.column_names, dtype=object)


assert MicrostructureCosts.table.column_names[3:] == list(COLUMNS)
