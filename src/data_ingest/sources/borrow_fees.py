"""What it costs to borrow each S&P 500 member, before every session.

The fee a short seller pays on the short legs of a backtest (quant-backtest B16,
its `borrow_fee` table), and what quant-trading would pay: Interactive Brokers'
own indicative figures. `prices.borrow_fees`, one row per member and session.

**Origin.** Interactive Brokers' public file of shortable US stocks, linked from
its "Shortstock Data Files" page (interactivebrokers.com/en/shortstock/
shortstock_files.php), no account or key: about 20,000 lines, 1.8 MB, rewritten
through the day. Only the index's members are kept. No terms specific to the
file were found on that page (read on 2026-12-27): the values are used here and
not redistributed (docs/sources.md, "Terms of use").

**Known before the open.** `date` is the first NYSE session that opens after
`file_time`, the time the broker wrote in the file (New York time), so a row may
be read for a decision at the open of its `date`. The evening's run writes the
next session's rows, and the morning's replaces them with a later file.

**No history.** The file is the present; there is no free archive. The table
starts the day the source first ran, and a day it did not run is missing for good.

**A missing fee is told apart from a missing stock.** `fee_rate` is NULL in three
cases that `status` separates, and only one of them means "cannot be borrowed":

| `status`          | when                                                              |
|-------------------|-------------------------------------------------------------------|
| `available`       | the broker has shares to lend, and gives the fee                  |
| `fee_unpublished` | it has shares, and writes NA for the fee                          |
| `no_supply`       | not in the file, although a file stored earlier had it            |
| `not_covered`     | in no file so far: a symbol written otherwise, or not lent at all |

A day without rows is a day without a file, not a day without supply. That
an absent stock has no shares to lend is a reading of the file, not the broker's
statement: it never lists one with 0 available.

**Units.** `fee_rate` and `rebate_rate` are in percent per year, as published.
The fee is what the borrower pays; the rebate is the interest left to them on
the cash of the sale, negative when the fee is above the interest rate. `available`
is a number of shares; `available_is_floor` says the broker wrote ">10000000".

**What can be wrong.** The fees are one broker's, and indicative: another lender
has other ones, and the rate of a loan already open can move within the day. A
backtest of the years before the table starts has no fee here, and must
not read the first ones back in time.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Callable, Collection, Dict, Iterator, List, NamedTuple, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from ._constituents import sp500_members
from ._expiries import nyse_sessions
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.borrow_fees")

URL = "https://www.interactivebrokers.com/shortstock/usa.txt"
#: Says what it is and no more.
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; borrow-fees/1.0)"}
NEW_YORK = ZoneInfo("America/New_York")
OPEN = time(9, 30)
FIELDS = ("SYM", "CUR", "CON", "REBATERATE", "FEERATE", "AVAILABLE")
#: Fewer members than this in the file is a broken file or another spelling of
#: the symbols, not a shortage (all 503 were there on 2026-12-25).
MIN_FOUND = 0.9


class Line(NamedTuple):
    conid: int
    fee_rate: Optional[Decimal]
    rebate_rate: Optional[Decimal]
    available: int
    available_is_floor: bool


def _rate(text: str) -> Optional[Decimal]:
    if text == "NA":
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"unreadable rate {text!r}") from None
    if not value.is_finite():
        raise ValueError(f"unreadable rate {text!r}")
    return value


def parse(text: str) -> Tuple[datetime, Dict[str, Line]]:
    """The file's time and its USD lines by symbol (BRK-B). The columns are read
    by name, and a file cut short is refused: its last line counts the others."""
    lines = text.splitlines()
    if len(lines) < 3 or not lines[0].startswith("#BOF|") or not lines[1].startswith("#SYM|"):
        raise ValueError("not a short stock file: its format has changed")
    _, day, clock = lines[0].split("|")[:3]
    written = datetime.strptime(f"{day} {clock}", "%Y.%m.%d %H:%M:%S").replace(tzinfo=NEW_YORK)
    header = lines[1].lstrip("#").split("|")
    missing = set(FIELDS) - set(header)
    if missing:
        raise ValueError(f"the short stock file has no column {sorted(missing)}")
    at = {name: header.index(name) for name in FIELDS}
    body, last = lines[2:-1], lines[-1]
    if last != f"#EOF|{len(body)}":
        raise ValueError(f"the short stock file is cut: {len(body)} lines, and it ends on {last[:40]!r}")
    out: Dict[str, Line] = {}
    for line in body:
        cells = line.split("|")
        if len(cells) != len(header):
            raise ValueError(f"unreadable line in the short stock file: {line[:80]!r}")
        if cells[at["CUR"]] != "USD":
            continue
        symbol = cells[at["SYM"]].replace(" ", "-").replace(".", "-")
        if symbol in out:
            raise ValueError(f"{symbol} is twice in the short stock file")
        available = cells[at["AVAILABLE"]]
        out[symbol] = Line(int(cells[at["CON"]]), _rate(cells[at["FEERATE"]]), _rate(cells[at["REBATERATE"]]),
                           int(available.lstrip(">")), available.startswith(">"))
    return written, out


def session_of(moment: datetime) -> date:
    """The first NYSE session that opens after `moment`."""
    local = moment.astimezone(NEW_YORK)
    first = local.date() if local.time() < OPEN else local.date() + timedelta(days=1)
    return nyse_sessions(first, first + timedelta(days=10))[0]


def _download(url: str) -> str:
    response = requests.get(url, headers=HEADERS, timeout=60)
    response.raise_for_status()
    return response.content.decode("utf-8", "replace")


class BorrowFees(Source):
    name = "borrow-fees"
    description = "Fee to borrow each S&P 500 member before each session, indicative (Interactive Brokers)"
    write_mode = WriteMode.UPSERT
    # Before the open, and the evening before in case the morning's run fails.
    schedule = "5 9,18 * * 1-5"
    schedule_timezone = "America/New_York"
    lookback_days = 0

    table = TableSpec(
        schema="prices",
        name="borrow_fees",
        columns=(
            Column("date", "DATE", nullable=False),
            Column("ticker", "TEXT", nullable=False),
            Column("status", "TEXT", nullable=False),
            Column("fee_rate", "NUMERIC"),
            Column("rebate_rate", "NUMERIC"),
            Column("available", "BIGINT"),
            Column("available_is_floor", "BOOLEAN"),
            Column("conid", "BIGINT"),
            Column("file_time", "TIMESTAMPTZ", nullable=False),
        ),
        primary_key=("date", "ticker"),
        indexes=(("ticker", "date"),),
    )

    def __init__(self, get: Callable[[str], str] = _download, now: Optional[Callable[[], datetime]] = None) -> None:
        self._get = get
        self._now = now or (lambda: datetime.now(NEW_YORK))

    def tickers(self) -> List[str]:
        return sp500_members()

    def fetch(self, window: Window) -> pd.DataFrame:
        return self.rows(())

    def frames(self, db, window: Window) -> Iterator[pd.DataFrame]:
        yield self.rows(self._seen(db))

    def _seen(self, db) -> Collection[str]:
        """The tickers a stored file had."""
        if not db.table_exists(self.table):
            return ()
        with db.connect() as conn:
            query = f"SELECT DISTINCT ticker FROM {self.table.qualified} WHERE conid IS NOT NULL"
            return {row[0] for row in conn.execute(query)}

    def rows(self, seen: Collection[str]) -> pd.DataFrame:
        """The rows of the session the present file is for."""
        written, lines = parse(self._get(URL))
        day, upcoming = session_of(written), session_of(self._now())
        if day != upcoming:
            raise RuntimeError(f"the short stock file is of {written:%Y-%m-%d %H:%M} New York time, for the session of {day}: "
                               f"nothing newer for that of {upcoming}")
        tickers = self.tickers()
        found = sum(t in lines for t in tickers)
        if found < MIN_FOUND * len(tickers):
            raise RuntimeError(f"only {found} of {len(tickers)} members are in the short stock file")
        rows = []
        for ticker in tickers:
            line = lines.get(ticker)
            if line is None:
                status = "no_supply" if ticker in seen else "not_covered"
                logger.warning("%s is not in the short stock file: %s", ticker, status)
                rows.append((day, ticker, status, None, None, None, None, None, written))
            else:
                status = "available" if line.fee_rate is not None else "fee_unpublished"
                rows.append((day, ticker, status, line.fee_rate, line.rebate_rate, line.available,
                             line.available_is_floor, line.conid, written))
        frame = pd.DataFrame(rows, columns=self.table.column_names, dtype=object)
        return frame
