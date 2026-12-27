"""What keeps the recordings from filling the disk.

Two things, done by the capture service between two messages (it is the one
that owns the files):

- a day that is over is compressed. The open day stays a plain file, which can
  be appended to and read at any offset; a closed one never changes again;
- a day older than the retention (`max_days`, 14 in production: the
  maintainer's choice of 2026-12-15, #18) goes, and so do the oldest days
  while the whole directory weighs more than its budget (`max_bytes`, a
  guard against a burst of activity), whatever the pair. Their events and
  checkpoints are deleted, their sidecar stays, and so do the rows computed
  from them in Postgres.

Compressing a day takes room before it gives any back, so it fails on a full
disk. The days past the retention go before it, and a day that cannot be
compressed keeps neither the others from it nor the budget from being applied
(#127). The budget comes last: a day not compressed yet weighs several times
what it will, and would push out older ones for nothing.

Nothing is ever taken from the day being recorded.
"""

from __future__ import annotations

import logging
import lzma
import os
import shutil
from datetime import date, timedelta
from pathlib import Path
from typing import Collection, Dict, Iterable, List, Tuple

from .files import CHECKPOINTS, EVENTS, PACKED, day_of, stem_of, with_suffix

logger = logging.getLogger("data_ingest.capture")

#: Level 6 of xz: four times smaller on BTC/USD, at a few megabytes a second.
PRESET = 6
#: The copy being written, until it is complete.
UNFINISHED = PACKED + ".tmp"


def _to_disk(path: Path) -> None:
    """Waits until a file, or the names in a directory, are on the disk."""
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def compress(path: Path) -> Path:
    """Replaces a day's event file by its compressed copy. The copy is
    complete, and on the disk under its name, before the original goes: a crash
    or a power cut leaves one or the other (#137). One that fails is removed:
    on a full disk, it takes the room that is lacking."""
    packed = with_suffix(stem_of(path), PACKED)
    temporary = with_suffix(stem_of(path), UNFINISHED)
    try:
        with open(path, "rb") as source, lzma.open(temporary, "wb", preset=PRESET) as target:
            shutil.copyfileobj(source, target, 1 << 20)
        _to_disk(temporary)
        os.replace(temporary, packed)
        _to_disk(packed.parent)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    path.unlink()
    return packed


def _closed_days(root: Path, today: date, busy: Collection[Path]) -> Dict[Tuple[date, Path], List[Path]]:
    """The event and checkpoint files of every day that is over, by day then
    stem: the order in which they are removed."""
    days: Dict[Tuple[date, Path], List[Path]] = {}
    for suffix in (EVENTS, PACKED, CHECKPOINTS):
        for path in root.glob(f"*/*/*{suffix}"):
            stem = stem_of(path)
            try:
                day = day_of(stem)
            except ValueError:
                continue  # not one of ours
            if day < today and with_suffix(stem, EVENTS) not in busy:
                days.setdefault((day, stem), []).append(path)
    return dict(sorted(days.items()))


def _remove(paths: Iterable[Path]) -> bool:
    """Removes files; says whether they are all gone. One that cannot be
    removed must not stop the housekeeping."""
    gone = True
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("%s cannot be removed: %s", path.name, exc)
            gone = False
    return gone


def tidy(root: Path, today: date, busy: Collection[Path] = (), max_bytes: int = 0,
         max_days: int = 0, unsettled: Collection[Path] = ()) -> Dict[str, int]:
    """Removes the days more than `max_days` before `today` (the `max_days`
    days before today are kept), compresses the others before today, then
    removes the oldest ones while the directory weighs more than `max_bytes`.
    0 disables either limit. A day that cannot be compressed is left as it is,
    for the next round.

    `busy` holds the event files a recorder still has open: after a night
    without the feed, the file of the day before is closed by the first
    message of the morning, not by midnight. `unsettled` holds those whose
    sidecar could not be completed: compressed, they could not be resumed any
    more, so they wait. They can be removed.
    """
    done = {"compressed": 0, "removed": 0}
    # Left by a compression that was killed: only this function compresses.
    _remove(root.glob(f"*/*/*{UNFINISHED}"))

    if max_days > 0:
        oldest_kept = today - timedelta(days=max_days)
        for (day, stem), paths in _closed_days(root, today, busy).items():
            if day >= oldest_kept:
                break
            if _remove(paths):
                done["removed"] += 1
                logger.info("Removed the events of %s: older than %d days", stem.name, max_days)

    for paths in _closed_days(root, today, busy).values():
        for path in paths:
            if path.name.endswith(EVENTS) and path not in unsettled:
                try:
                    before = path.stat().st_size
                    packed = compress(path)
                except Exception as exc:
                    logger.warning("%s cannot be compressed, it stays as it is: %s", path.name, exc)
                    continue
                done["compressed"] += 1
                logger.info("Compressed %s: %d to %d bytes", packed.name, before, packed.stat().st_size)

    if max_bytes > 0:
        total = sum(path.stat().st_size for path in root.rglob("*") if path.is_file())
        for (_, stem), paths in _closed_days(root, today, busy).items():
            if total <= max_bytes:
                break
            weights = {path: path.stat().st_size for path in paths}
            gone = _remove(paths)
            total -= sum(weight for path, weight in weights.items() if not path.exists())
            if gone:
                done["removed"] += 1
                logger.warning("Removed the events of %s: the recordings weigh more than %d bytes",
                               stem.name, max_bytes)
    return done
