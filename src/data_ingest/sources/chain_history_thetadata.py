"""ThetaData end-of-day option chains, from the backfill files, into
`options.chain_history` (source `thetadata`).

**Origin.** The one-off backfill of #50: `fetch_eod.py` asked a Theta
Terminal (v3 API, free account) for every expiration of SPXW, SPX, XSP,
SPY, QQQ and IWM, one NYSE session at a time, from 2023-06-01 (the first day
the free account serves) to 2026-12-10, and kept each answer as it came, in
`<THETADATA_DIR>/raw/<ROOT>/<YYYY-MM-DD>.csv.gz` (default
`~/data/thetadata`), every request logged in `manifest.jsonl`. The daily
capture from 2026-12 on is `options-chain-thetadata` (#62), same parser,
same source value.

**Method.** One unit per (ticker, session): the SPX and SPXW files of a day
are one unit, both being ^SPX, which a snapshot write replaces as a whole.
The origin is the files' names and SHA-256, so a file that changes is read
again. Parsing is `_chain_history.parse_thetadata`: the quote is the last
NBBO OPRA reported when ThetaData built its report, at 17:15 New York
(`quote_time`), not a 16:00 or 16:15 snapshot; the index options stop
trading at 16:15 and the ETF options at 16:00 or 16:15, so the quote is the
close's, unless a contract is quoted after hours (Cboe's global trading
hours on SPX and SPXW start at 20:15, after the report).

**Licence.** ThetaData's individual plans are for personal, non-business
use, without redistribution: the rows stay on this machine
(docs/sources.md, "Terms of use").

**What can be wrong.**
- The free account's history starts on 2023-06-01; earlier days are not in
  the files.
- A session whose request failed has no file: the manifest says why
  (`http_*`). The backfill of #50 has none missing.
- No open interest and no underlying price: ThetaData serves them from
  other endpoints, not asked.
- 40 crossed quotes (bid > ask) on the ETF options over the backfill, none on
  the index options: stored as given, counted by the acceptance check.

Run by hand: `ingest run chain-history-thetadata --full`.
"""

from __future__ import annotations

import hashlib
import os
from datetime import date
from pathlib import Path
from typing import Dict, Iterator, List

from ._chain_history import ChainHistoryLoader, Unit, thetadata_frame, ticker_of

#: The roots the backfill asked for.
ROOTS = ("SPXW", "SPX", "XSP", "SPY", "QQQ", "IWM")


def thetadata_dir() -> Path:
    return Path(os.getenv("THETADATA_DIR") or Path.home() / "data" / "thetadata")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ChainHistoryThetaData(ChainHistoryLoader):
    name = "chain-history-thetadata"
    description = "ThetaData end-of-day option chains from the #50 backfill files (manual, into options.chain_history)"
    history_source = "thetadata"

    def __init__(self, directory: Path | None = None) -> None:
        super().__init__()
        self._directory = directory

    @property
    def directory(self) -> Path:
        return self._directory or thetadata_dir()

    def files(self) -> Dict[tuple, Dict[str, Path]]:
        """(day, ticker) -> {root: file}."""
        raw = self.directory / "raw"
        if not raw.is_dir():
            raise FileNotFoundError(f"{raw} does not exist: set THETADATA_DIR to the backfill's directory")
        found: Dict[tuple, Dict[str, Path]] = {}
        for root in ROOTS:
            for path in sorted((raw / root).glob("*.csv.gz")):
                day = date.fromisoformat(path.name[:10])
                found.setdefault((day, ticker_of(root)), {})[root] = path
        return found

    def units(self) -> Iterator[Unit]:
        for (day, ticker), parts in sorted(self.files().items()):
            names: List[str] = [f"{root}/{path.name}@{_sha256(path)[:16]}" for root, path in sorted(parts.items())]
            yield Unit(
                origin=self.versioned("+".join(names)),
                first=day,
                last=day,
                read=lambda parts=parts, day=day: thetadata_frame(dict(parts), day),
            )
