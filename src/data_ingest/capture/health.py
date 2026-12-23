"""Whether the order books are being recorded, read from the sidecars.

- `feed`: the last event of a pair is recent. False from `SILENT` without one,
  as long as it lasts, whatever the reason: the connection, the exchange, a
  book that cannot be had, a recorder that is stopped or blocked.
- `day`: today's recording lacks less than `MOST_LOST`. False from the moment
  the count passes it until midnight UTC, so an outage that is over by the time
  anyone looks is still said: a server that was off cannot say it while off.

The service answers both on its health page (`core/health.py`), and
`capture-catalogue` fails when `feed` does.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

from .files import SIDECAR
from .outage import SECOND, seconds_without_data

CHECKS = ("feed", "day")

#: Reconnecting takes seconds, and tries are a minute apart at most. From 9 to
#: 22 December 2026 the longest hole that was not an outage lasted 20 s.
SILENT = timedelta(minutes=3)
#: The worst ordinary day lacked 159 s, in 15 holes (15 December 2026).
MOST_LOST = timedelta(minutes=5)


def _sidecars(root: Path, pair: str) -> List[Path]:
    """The sidecars of a pair, the latest day first."""
    return sorted(root.glob(f"*/{pair}/{pair}-????-??-??{SIDECAR}"), key=lambda path: path.name, reverse=True)


def feed_health(root: Path, pair: str, now: datetime) -> Tuple[bool, str]:
    for path in _sidecars(root, pair):
        sidecar = json.loads(path.read_text())
        last = sidecar.get("last_ts")
        if last is None:
            # Written before `last_ts` existed, or by a recorder that has not
            # gone over what an earlier one left: the receive time is known.
            last = sidecar.get("last_ts_recv")
        if last is not None:
            at = datetime.fromtimestamp(last / SECOND, tz=timezone.utc)
            return now - at <= SILENT, f"{pair}: last event {at:%Y-%m-%d %H:%M:%S} UTC"
    return False, f"{pair}: no event recorded"


def day_health(root: Path, pair: str, now: datetime) -> Tuple[bool, str]:
    midnight = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    today = [path for path in _sidecars(root, pair) if path.name == f"{pair}-{midnight:%Y-%m-%d}{SIDECAR}"]
    if today:
        lost = seconds_without_data(json.loads(today[0].read_text()), now)
    else:
        lost = (now - midnight).total_seconds()
    if lost is None:
        return True, f"{pair}: time without data today unknown"
    return lost <= MOST_LOST.total_seconds(), f"{pair}: {lost:.0f} s without data today"


def health(root: Path, pairs: Sequence[str], now: datetime) -> Dict[str, Tuple[bool, str]]:
    state = {}
    for name, check in zip(CHECKS, (feed_health, day_health)):
        found = [check(root, pair, now) for pair in pairs]
        state[name] = (all(ok for ok, _ in found), "; ".join(text for _, text in found))
    return state
