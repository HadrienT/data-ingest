"""OptionsDX end-of-day option chains, 2010-2023, into
`options.chain_history` (source `optionsdx`).

**Origin.** OptionsDX's "End of Day" products, ordered (free) on 2026-12-11
for data-ingest #44 and kept as delivered in `<OPTIONSDX_DIR>/raw` (default
`~/data/optionsdx`, see its PROVENANCE.md): one `.7z` per year or quarter
and underlying, each holding one text file per month. SPX and SPY from
2010-01, QQQ from 2012-01, all to 2023-12. Loaded by default: SPX, SPY and
QQQ (`OPTIONSDX_UNDERLYINGS`, comma-separated, among `SUPPORTED`). VIX
(options on its futures) and BTC (Deribit) are not equity or index chains
under this table's conventions and are not loaded.

**Method.** One unit per monthly text file, read by streaming it out of its
archive through the `7z` program (`7z e -so`): no Python 7z library is in
the lock file, the program is on the host where the loader runs, and the
archives are the vendor's, tested with `7z t`. The origin is the archive,
the file and its CRC from the archive's listing. A text row holds the call
and the put of one (quote date, expiry, strike) side by side: it becomes two
rows. `quote_time` is `QUOTE_READTIME` (16:00 New York), `underlying_price`
`UNDERLYING_LAST`, the sizes come from `"bid x ask"`. A side with no bid, no
ask, no last price and no volume is not stored. The vendor's IV and Greeks
are not stored. No open interest in these files.

**SPX roots.** The files have no option root: the AM-settled monthly (SPX)
and the PM-settled SPXW are not told apart. The rule, per quote date, with
S the standard monthly settlement day (the third Friday, or the session
before it when it is a holiday) and L the session before S (the AM
monthly's last trading day):

- an expiry dated L while no expiry is dated S that day: the AM monthly,
  dated on its last trading day (2010 to mid-2016, checked on every
  quarterly expiry): **root SPX, expiry S**;
- an expiry dated S, or dated L while one is dated S: **ambiguous**, root
  `SPX/SPXW`, expiry as given. From late 2016 the third Friday has one row
  per strike although both roots are listed, and which one OptionsDX kept
  is unknown; the Thursday next to it is then either the AM monthly (2016,
  2018) or an SPXW Thursday weekly (from 2022);
- an expiry dated a day that is not an NYSE session (a few Sundays in 2019,
  two holidays): ambiguous too;
- any other expiry: a PM-settled weekly, end-of-month or quarterly,
  **root SPXW**.

`options-chain-iv` knows no settlement for `SPX/SPXW` and rejects those
expiries (`unknown_root`): kept, never guessed.

**Licence.** None published; the site gives the data "as-is". Used under
this repository's rule: personal, internal use, never redistributed
(docs/sources.md, "Terms of use").

**What can be wrong.**
- The monthly SPX expiries from late 2016 are ambiguous (above): a backtest
  that needs the AM monthly there needs another source.
- The equity options' monthly expiries before 2015 may be dated on the
  Saturday OCC listed them for (the GitHub mirror does): stored as given.
- The vendor states "an error tolerance of less than 1%" and "a
  completeness factor of over 99%"; missing sessions are listed by the
  acceptance check.
- TSLA lacks 2021-10 to 2021-12 (not loaded by default).

Run by hand: `ingest run chain-history-optionsdx --full`.
"""

from __future__ import annotations

import io
import logging
import os
import re
import shutil
import subprocess
from datetime import date, timedelta
from pathlib import Path
from typing import Iterator, List, Tuple

import numpy as np
import pandas as pd

from ._chain_history import ChainHistoryLoader, Unit, is_session

logger = logging.getLogger("data_ingest.chain_history_optionsdx")

#: OptionsDX underlying -> (ticker, root). SPX's root is decided per expiry
#: (`spx_roots`).
SUPPORTED = {
    "spx": ("^SPX", None), "spy": ("SPY", "SPY"), "qqq": ("QQQ", "QQQ"), "aapl": ("AAPL", "AAPL"),
    "nvda": ("NVDA", "NVDA"), "tsla": ("TSLA", "TSLA"), "slv": ("SLV", "SLV"), "uvxy": ("UVXY", "UVXY"),
}
DEFAULT_UNDERLYINGS = ("spx", "spy", "qqq")
AMBIGUOUS_ROOT = "SPX/SPXW"

_ARCHIVE = re.compile(r"^(?P<sym>[a-z]+)_eod_\d{4}.*\.7z$")
_INNER = re.compile(r"^(?P<sym>[a-z]+)_eod_(?P<year>\d{4})(?P<month>\d{2})\.txt$")
_USED = ["QUOTE_READTIME", "QUOTE_DATE", "UNDERLYING_LAST", "EXPIRE_DATE", "C_VOLUME", "C_LAST", "C_SIZE",
         "C_BID", "C_ASK", "STRIKE", "P_BID", "P_ASK", "P_SIZE", "P_LAST", "P_VOLUME"]


def optionsdx_dir() -> Path:
    return Path(os.getenv("OPTIONSDX_DIR") or Path.home() / "data" / "optionsdx")


def underlyings() -> List[str]:
    configured = os.getenv("OPTIONSDX_UNDERLYINGS", "")
    chosen = [u.strip().lower() for u in configured.split(",") if u.strip()] or list(DEFAULT_UNDERLYINGS)
    unknown = [u for u in chosen if u not in SUPPORTED]
    if unknown:
        raise ValueError(f"OPTIONSDX_UNDERLYINGS: {unknown} not supported; choose among {sorted(SUPPORTED)}")
    return chosen


# ---------------------------------------------------------------- archives


def _seven_zip() -> str:
    program = shutil.which("7z") or shutil.which("7za")
    if program is None:
        raise RuntimeError("the 7z program is needed to read the OptionsDX archives (apt install p7zip-full)")
    return program


def list_archive(path: Path) -> List[Tuple[str, str]]:
    """The (file name, CRC) of each file in a 7z archive."""
    out = subprocess.run([_seven_zip(), "l", "-slt", str(path)], capture_output=True, text=True, check=True).stdout
    entries, name = [], None
    for line in out.splitlines():
        if line.startswith("Path = "):
            name = line[7:].strip()
        elif line.startswith("CRC = ") and name is not None:
            entries.append((name, line[6:].strip()))
            name = None
    return [(n, crc) for n, crc in entries if n != path.name]


def read_member(path: Path, member: str) -> bytes:
    done = subprocess.run([_seven_zip(), "e", "-so", str(path), member], capture_output=True, check=True)
    return done.stdout


# ------------------------------------------------------------------ parsing


def parse_optionsdx(data: bytes, underlying: str) -> pd.DataFrame:
    """One OptionsDX text file, the call and put of each row apart, in the
    table's columns (`source` left to the caller)."""
    if not data.strip():
        return pd.DataFrame()
    raw = pd.read_csv(io.BytesIO(data), skipinitialspace=True, dtype=str, keep_default_na=False)
    raw.columns = [c.strip().strip("[]") for c in raw.columns]
    missing = [c for c in _USED if c not in raw.columns]
    if missing:
        raise ValueError(f"OptionsDX {underlying}: columns {missing} missing")
    raw = raw[_USED].apply(lambda s: s.str.strip())
    ticker, root = SUPPORTED[underlying]
    day = pd.to_datetime(raw["QUOTE_DATE"]).dt.date
    expiry = pd.to_datetime(raw["EXPIRE_DATE"]).dt.date
    quote_time = pd.to_datetime(raw["QUOTE_READTIME"]).dt.tz_localize("America/New_York").dt.tz_convert("UTC")
    common = pd.DataFrame({
        "date": day, "ticker": ticker, "expiry": expiry, "strike": _number(raw["STRIKE"]),
        "underlying_price": _number(raw["UNDERLYING_LAST"]), "quote_time": quote_time,
    })
    sides = []
    for prefix, option_type in (("C", "call"), ("P", "put")):
        sizes = raw[f"{prefix}_SIZE"].str.extract(r"^\s*(\d+)\s*x\s*(\d+)\s*$")
        side = common.copy()
        side["option_type"] = option_type
        side["bid"] = _number(raw[f"{prefix}_BID"])
        side["ask"] = _number(raw[f"{prefix}_ASK"])
        side["bid_size"] = pd.to_numeric(sizes[0], errors="coerce").astype("Int64")
        side["ask_size"] = pd.to_numeric(sizes[1], errors="coerce").astype("Int64")
        side["last_price"] = _number(raw[f"{prefix}_LAST"])
        side["volume"] = pd.to_numeric(_number(raw[f"{prefix}_VOLUME"]), errors="coerce").round().astype("Int64")
        quoted = side[["bid", "ask", "last_price"]].notna().any(axis=1) | side["volume"].notna()
        sides.append(side[quoted.to_numpy()])
    out = pd.concat(sides, ignore_index=True)
    if root is None:
        out["root"], out["expiry"] = spx_roots(out["date"], out["expiry"])
    else:
        out["root"] = root
    out["open_interest"] = None
    out["last_trade_date"] = None
    return out


def _number(values: pd.Series) -> pd.Series:
    return pd.to_numeric(values.replace("", np.nan), errors="coerce")


def monthly_settlement(year: int, month: int) -> date:
    """The standard monthly's settlement day: the third Friday, or the
    session before it when that Friday is a holiday."""
    first = date(year, month, 1)
    day = first + timedelta(days=(4 - first.weekday()) % 7 + 14)
    while not is_session(day):
        day -= timedelta(days=1)
    return day


def _previous_session(day: date) -> date:
    day -= timedelta(days=1)
    while not is_session(day):
        day -= timedelta(days=1)
    return day


def spx_roots(dates: pd.Series, expiries: pd.Series) -> Tuple[pd.Series, pd.Series]:
    """Root and expiry of each SPX row by the module docstring's rule."""
    frame = pd.DataFrame({"date": dates.to_numpy(), "expiry": expiries.to_numpy()})
    pairs = frame.drop_duplicates().reset_index(drop=True)
    listed = pairs.groupby("date")["expiry"].agg(set).to_dict()
    settle: dict = {}
    decided = []
    for quote_date, expiry in pairs.itertuples(index=False):
        month = (expiry.year, expiry.month)
        if month not in settle:
            s = monthly_settlement(*month)
            settle[month] = (s, _previous_session(s))
        s, last_trading = settle[month]
        if not is_session(expiry) or expiry == s:
            decided.append((AMBIGUOUS_ROOT, expiry))
        elif expiry == last_trading:
            decided.append((AMBIGUOUS_ROOT, expiry) if s in listed[quote_date] else ("SPX", s))
        else:
            decided.append(("SPXW", expiry))
    pairs["root"] = [d[0] for d in decided]
    pairs["stored"] = [d[1] for d in decided]
    merged = frame.merge(pairs, on=["date", "expiry"], how="left")
    return (pd.Series(merged["root"].to_numpy(), index=dates.index),
            pd.Series(merged["stored"].to_numpy(), index=dates.index))


# ------------------------------------------------------------------ source


class ChainHistoryOptionsDX(ChainHistoryLoader):
    name = "chain-history-optionsdx"
    description = "OptionsDX end-of-day option chains 2010-2023, SPX/SPY/QQQ (manual, into options.chain_history)"
    history_source = "optionsdx"

    def __init__(self, directory: Path | None = None) -> None:
        super().__init__()
        self._directory = directory

    @property
    def directory(self) -> Path:
        return self._directory or optionsdx_dir()

    def members(self) -> List[Tuple[date, str, Path, str, str]]:
        """(month, underlying, archive, file, CRC) of every monthly file to
        load, in date order; a file found in two archives is an error."""
        raw = self.directory / "raw"
        if not raw.is_dir():
            raise FileNotFoundError(f"{raw} does not exist: set OPTIONSDX_DIR")
        chosen = set(underlyings())
        found, seen = [], {}
        for archive in sorted(raw.glob("*.7z")):
            match = _ARCHIVE.match(archive.name)
            if not match or match["sym"] not in chosen:
                continue
            for member, crc in list_archive(archive):
                inner = _INNER.match(member)
                if not inner:
                    logger.warning("optionsdx: %s in %s is not a monthly file, skipped", member, archive.name)
                    continue
                if member in seen:
                    raise ValueError(f"optionsdx: {member} is in {seen[member]} and {archive.name}")
                seen[member] = archive.name
                month = date(int(inner["year"]), int(inner["month"]), 1)
                found.append((month, inner["sym"], archive, member, crc))
        return sorted(found, key=lambda m: (m[0], m[1]))

    def units(self) -> Iterator[Unit]:
        for month, underlying, archive, member, crc in self.members():
            last = (pd.Timestamp(month) + pd.offsets.MonthEnd(0)).date()
            yield Unit(
                origin=self.versioned(f"{archive.name}/{member}@{crc}"),
                first=month,
                last=last,
                read=lambda archive=archive, member=member, underlying=underlying: parse_optionsdx(
                    read_member(archive, member), underlying),
            )
