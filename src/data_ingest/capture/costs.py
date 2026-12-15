"""What trading a pair cost on one day, computed from a day file by replaying it.

The measures are `quant-microstructure`'s (`measures/spread.hpp`,
`measures/tape.hpp`), so that the cost a backtest declares is the one that
repository would measure on the same file:

- **A trade** is one aggressive order: the Trade events that follow one
  another with the same exchange time and the same aggressor side are one
  trade, at their volume-weighted price (`Tape`, after Bouchaud, Gefen,
  Potters & Wyart 2004). Each trade counts once, whatever its size.
- **The effective half-spread** of a trade is `e (p - m)`: `e` is +1 for a
  buyer and -1 for a seller, `p` its price, `m` the mid of the book just
  before its first fill (`spreadDecomposition`). It is what the aggressor
  paid over the mid. Averaged over the trades that had a quote before them.
  Divided by `m` it is a proportional cost, the one to declare to a backtest.
- **The quoted spread** is the best ask minus the best bid, weighted by the
  time it held (`timeWeightedSpread`): its mean, and its median over time.

Two differences, both on time the book is not trusted: the time from a hole
of the feed to the fresh book after it counts in no spread, and neither does a
crossed or one-sided book, which `quant-microstructure` would count as a
negative or missing spread. A trade during that time has no quote and no
effective spread.

Only what happened on the file's own UTC day, on the exchange's clock, is
measured: a file starts with the book as it stood a moment before midnight
(`microstructure_bars.py`). The quoted time ends at the last event.

From the files and not from `microstructure.bars_1m`: a bar keeps the top of
the book at the end of its minute, not the mid before each trade, and the
effective spread needs the latter.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Dict, Optional

from .book import Book
from .events import RECORD, EventType, Side
from .files import record_chunks

DAY_NS = 86_400 * 1_000_000_000

COLUMNS = ("events", "gaps", "quoted_seconds", "quoted_spread_mean", "quoted_spread_median",
           "quoted_spread_rel_mean", "trades", "fills", "volume", "notional", "effective_trades",
           "effective_half_spread", "effective_half_spread_rel")


def _median(durations: Dict[int, int]) -> Optional[int]:
    """The value held half of the time: the smallest whose cumulated time
    reaches half of the total."""
    total = sum(durations.values())
    if not total:
        return None
    seen = 0
    for value in sorted(durations):
        seen += durations[value]
        if 2 * seen >= total:
            return value
    return None  # unreachable


def day_costs(path: Path, day: date, price_decimals: int, qty_decimals: int) -> tuple:
    """The measures of `day` in a day file, open or compressed, as a tuple in
    the order of `COLUMNS`. Spreads are in the quote currency, volume in the
    base currency, `notional` (the traded amount) in the quote currency; the
    `_rel` measures are fractions of the mid."""
    ticks, lots = 10 ** price_decimals, 10 ** qty_decimals
    start = int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()) * 1_000_000_000
    end = start + DAY_NS
    book = Book()
    best = book.best
    buy, sell = Side.BUY, Side.SELL
    add, cancel, trade, clear = EventType.ADD, EventType.CANCEL, EventType.TRADE, EventType.CLEAR

    events = gaps = fills = volume = notional = trades = 0
    #: Spread in ticks -> nanoseconds it held; and the time-weighted sums.
    held: Dict[int, int] = {}
    quoted = spread_time = 0
    rel_time = 0.0
    effective_trades = 0
    effective = effective_rel = 0.0

    last_seq = None
    at = start
    bid = ask = None
    known = False
    #: The trade being read: (ts, side, mid before it or None, qty, price × qty).
    pending: Optional[list] = None

    def settle() -> None:
        nonlocal trades, effective_trades, effective, effective_rel
        ts_, side_, mid, qty_, amount = pending
        trades += 1
        if mid is not None:
            sign = 1.0 if side_ == buy else -1.0
            paid = sign * (amount / qty_ - mid)
            effective_trades += 1
            effective += paid
            effective_rel += paid / mid

    for chunk in record_chunks(path, strict=False):
        for ts, ts_recv, seq, order_id, price, qty, kind, side in RECORD.iter_unpack(chunk):
            hole = last_seq is not None and seq != last_seq + 1
            last_seq = seq
            if hole:
                known = False
            inside = start <= ts < end

            # The book as it was left held from `at` to this event.
            until = min(ts, end)
            if until > at:
                if known and bid is not None and ask is not None and ask > bid:
                    elapsed = until - at
                    spread = ask - bid
                    held[spread] = held.get(spread, 0) + elapsed
                    quoted += elapsed
                    spread_time += spread * elapsed
                    rel_time += 2 * spread / (ask + bid) * elapsed
                at = until

            if pending is not None and not (kind == trade and ts == pending[0] and side == pending[1]):
                settle()
                pending = None

            if inside:
                events += 1
                if hole:
                    gaps += 1
            try:
                if kind == add:
                    book.add(order_id, Side(side), price, qty)
                elif kind == trade:
                    book.reduce(order_id, qty)  # first: a fill the book refuses is not counted
                    if inside:
                        if pending is None:
                            two_sided = known and bid is not None and ask is not None and ask > bid
                            pending = [ts, side, (bid + ask) / 2 if two_sided else None, 0, 0]
                        pending[3] += qty
                        pending[4] += price * qty
                        fills += 1
                        volume += qty
                        notional += price * qty
                elif kind == cancel:
                    book.reduce(order_id, qty)
                elif kind == clear:
                    book.clear()
                    known = True
                else:
                    continue
            except ValueError:
                continue  # an event a strict book refuses: `capture-verify` counts them
            bid, ask = best(buy), best(sell)

    if pending is not None:
        settle()
    median = _median(held)
    return (
        events,
        gaps,
        quoted / 1e9,
        spread_time / quoted / ticks if quoted else None,
        median / ticks if median is not None else None,
        rel_time / quoted if quoted else None,
        trades,
        fills,
        volume / lots,
        notional / ticks / lots,
        effective_trades,
        effective / effective_trades / ticks if effective_trades else None,
        effective_rel / effective_trades if effective_trades else None,
    )
