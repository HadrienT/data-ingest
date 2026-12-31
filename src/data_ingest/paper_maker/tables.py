"""What the paper market maker writes, in the `microstructure` schema.

- `paper_maker_config`: one row per set of settings, under the id every other row
  carries. Other settings are another id, never the same series.
- `paper_maker_parameters`: what the quotes used, and from when. One row at
  midnight UTC and one per change during the day; `quoting` is false when there was
  nothing usable, and `reason` says why. Written before it is used: a restart reads
  it back, so that it replays the day with the same parameters at the same times.
- `paper_maker_1m`: the account at the end of each minute, as of the last event
  of the minute. Money and counts run **from midnight UTC**: a day starts flat, and
  what is held at its end is valued at the mid. `pnl` = `spread` + `inventory` -
  `fees`. The row of 23:59 says that the day is complete.
- `paper_maker_fills`: every fill. `mid_before` is the mid just before it;
  `markout_*` is sign x (mid that much later - price), per coin, NULL until it is
  known, and for good when it falls in a hole of the recording.

Prices and money in the quote currency (dollars), quantities in coins.
"""

from __future__ import annotations

from ..core.spec import Column, TableSpec

_DAY = (
    Column("venue", "TEXT", nullable=False),
    Column("pair", "TEXT", nullable=False),
    Column("date", "DATE", nullable=False),
    Column("config_id", "TEXT", nullable=False),
)
_SHA = Column("library_sha", "TEXT", nullable=False)

CONFIG = TableSpec(
    schema="microstructure",
    name="paper_maker_config",
    columns=(
        Column("config_id", "TEXT", nullable=False),
        Column("gamma", "DOUBLE PRECISION", nullable=False),
        Column("order_size", "DOUBLE PRECISION", nullable=False),
        Column("inventory_limit", "DOUBLE PRECISION", nullable=False),
        Column("latency", "DOUBLE PRECISION", nullable=False),
        Column("maker_fee", "DOUBLE PRECISION", nullable=False),
        Column("skew", "BOOLEAN", nullable=False),
        Column("sigma_parameter", "TEXT", nullable=False),
        Column("first_seen", "TIMESTAMPTZ", nullable=False),
    ),
    primary_key=("config_id",),
)

PARAMETERS = TableSpec(
    schema="microstructure",
    name="paper_maker_parameters",
    columns=(
        *_DAY,
        Column("since", "TIMESTAMPTZ", nullable=False),
        Column("quoting", "BOOLEAN", nullable=False),
        Column("reason", "TEXT"),
        Column("calibration_date", "DATE"),
        Column("sigma", "DOUBLE PRECISION"),
        Column("k", "DOUBLE PRECISION"),
        Column("a", "DOUBLE PRECISION"),
        _SHA,
    ),
    primary_key=("venue", "pair", "date", "config_id", "since"),
)

MINUTES = TableSpec(
    schema="microstructure",
    name="paper_maker_1m",
    columns=(
        *_DAY,
        Column("ts", "TIMESTAMPTZ", nullable=False),
        Column("bid", "DOUBLE PRECISION"),
        Column("ask", "DOUBLE PRECISION"),
        Column("mid", "DOUBLE PRECISION"),
        Column("position", "DOUBLE PRECISION", nullable=False),
        Column("pnl", "DOUBLE PRECISION", nullable=False),
        Column("spread", "DOUBLE PRECISION", nullable=False),
        Column("inventory", "DOUBLE PRECISION", nullable=False),
        Column("fees", "DOUBLE PRECISION", nullable=False),
        Column("fills", "BIGINT", nullable=False),
        Column("orders_sent", "BIGINT", nullable=False),
        Column("post_only_rejected", "BIGINT", nullable=False),
        Column("holes", "BIGINT", nullable=False),
        Column("unknown_seconds", "DOUBLE PRECISION", nullable=False),
        _SHA,
    ),
    primary_key=("venue", "pair", "config_id", "ts"),
    indexes=(("date",),),
)

FILLS = TableSpec(
    schema="microstructure",
    name="paper_maker_fills",
    columns=(
        *_DAY,
        Column("n", "BIGINT", nullable=False),
        Column("ts", "TIMESTAMPTZ", nullable=False),
        Column("side", "TEXT", nullable=False),
        Column("price", "DOUBLE PRECISION", nullable=False),
        Column("quantity", "DOUBLE PRECISION", nullable=False),
        Column("maker", "BOOLEAN", nullable=False),
        Column("mid_before", "DOUBLE PRECISION"),
        Column("markout_1s", "DOUBLE PRECISION"),
        Column("markout_10s", "DOUBLE PRECISION"),
        Column("markout_60s", "DOUBLE PRECISION"),
        _SHA,
    ),
    primary_key=("venue", "pair", "date", "config_id", "n"),
    indexes=(("ts",),),
)

ALL = (CONFIG, PARAMETERS, MINUTES, FILLS)
