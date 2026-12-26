"""The terms of the listed derivatives in `refdata`, shared by
`derivative-products` and `derivative-contracts`.

Leading underscore so the registry's auto-discovery skips this module.

**Products.** One `Product` per trading class (the option root, or the
future's root): what every contract of the class shares. The values are the
exchanges' contract specifications, the same quant-trading cross-checks
(`quant_trading/products/specs.py`, read 2026-12-11), from:

- CME Group, contract specifications of the E-mini and Micro E-mini S&P 500,
  Nasdaq-100 and Russell 2000 futures;
- Cboe, SPX, SPX Weeklys (SPXW) and XSP product specifications; SPXO's, the
  AM-settled weeklies, read 2026-12-26 (multiplier 100, European, 0.05 under
  3.00 and 0.10 above, cash on SET), listed from 9 November 2026 (Cboe's
  notice "Cboe Options to List S&P 500 AM-Settled Expiring Weekly Options");
- OCC, "Characteristics and Risks of Standardized Options" for the equity and
  ETF options: American, physical delivery of 100 shares unless adjusted.

The ticks of RTY, M2K (0.10 point, CME's FAQ "Return of the Russell 2000")
and XSP (0.01 on every series, Cboe's XSP specification) were checked on
2026-12-11. `valid_from` is
the day the row's terms are asserted from, the product's launch when it
launched after 2010 (the micro futures, RTY on CME), else 2010-01-01, and for
the equity options the first chains captured: earlier terms (tick regimes,
SPX's settlement before 1992) were not checked. A change of terms is a new
row with a later `valid_from`, the old one closed by `valid_to`, never an
edit of the old row.

**Contract keys** are quant-trading's `Contract.key`
(`quant_trading/domain/contracts.py`): `FUT:CME:MES:USD:20270319`,
`OPT:CBOE:SPXW:USD:20261218:C:6000`, `OPT:SMART:AAPL:USD:20270115:P:252.5`.
quant-trading looks a contract up by that key, so it is built here exactly as
it builds it.

**Futures** have no chain to read them from: their contracts come from the
listing rule. Quarterly (March, June, September, December), expiring on the
third Friday of the month, or on the NYSE session before it when that Friday
is not one (the final settlement is the Special Opening Quotation of the
index, computed from that morning's NYSE opens). What can be wrong: a rule
is not a listing. A contract CME has not listed yet, or one it lists outside
the cycle, is not seen; the listing date is not known, so `valid_from` is a
year before the expiry, a bound inside CME's listing depth (at least five
quarters), not the day it was listed.

**OCC adjustments** are announced in OCC's Information Memos, which no
program here reads: OCC's website terms forbid automated access (clause (p)
of its Terms and Conditions, updated 2025-02-05) and the site answers a
script with a Cloudflare challenge. `OCC_MEMOS` holds the memos copied by
hand, so that an adjusted root seen in the chains is either accounted for by
one or reported (`unexplained_adjusted_roots`). What can be wrong: a memo
copied wrong (its number, its date, the roots it names), and an adjusted
root the chains never show (Yahoo lists the roots it lists), which is then
never checked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
from typing import Dict, List, Optional, Sequence, Tuple

import psycopg
from psycopg import sql

D = Decimal


@dataclass(frozen=True)
class Product:
    trading_class: str
    sec_type: str  # "FUT" | "OPT", quant-trading's SecType values
    symbol: str  # the underlying, as quant-trading's Contract.symbol
    exchange: str  # as quant-trading keys it: CME, CBOE, SMART
    multiplier: Decimal
    tick_size: Decimal  # the minimum tick
    #: Price-dependent ticks: `tick_above` applies at `tick_threshold` and
    #: above, `tick_size` below. None: one tick throughout.
    tick_threshold: Optional[Decimal]
    tick_above: Optional[Decimal]
    exercise_style: Optional[str]  # "european" | "american"; None for a future
    settlement_type: str  # "cash" | "physical"
    #: When the final settlement value is fixed: "am", the Special Opening
    #: Quotation of the expiry day; "pm", the official close. None for a
    #: physically settled option, which delivers shares.
    settlement_time: Optional[str]
    timezone: str  # the listing exchange's
    deliverable: str
    valid_from: date
    valid_to: Optional[date] = None
    note: str = ""


def _future(root: str, index: str, multiplier: str, tick: str, launched: date, note: str = "") -> Product:
    return Product(
        root, "FUT", root, "CME", D(multiplier), D(tick), None, None, None, "cash", "am", "America/Chicago",
        f"cash: {multiplier} USD x the Special Opening Quotation of {index}", launched, note=note,
    )


def _index_option(root: str, index: str, tick: str, threshold: Optional[str], above: Optional[str],
                  settlement_time: str, launched: date, note: str = "") -> Product:
    return Product(
        root, "OPT", index, "CBOE", D(100), D(tick), D(threshold) if threshold else None,
        D(above) if above else None, "european", "cash", settlement_time, "America/Chicago",
        f"cash: 100 USD x the intrinsic value at the "
        f"{'Special Opening Quotation' if settlement_time == 'am' else 'official close'} of {index}",
        launched, note=note,
    )


#: The first day of option chains captured (options-chain-snapshot); the
#: equity option terms are asserted from it.
CHAINS_FROM = date(2026, 10, 1)

#: SPY, QQQ and IWM quote in 0.01 throughout (Penny Interval Program); the
#: other names of options-chain-snapshot in 0.01 below 3.00, 0.05 above.
PENNY_THROUGHOUT = ("SPY", "QQQ", "IWM")
EQUITY_ROOTS = ("SPY", "QQQ", "IWM", "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA")


def _equity_option(root: str) -> Product:
    penny = root in PENNY_THROUGHOUT
    return Product(
        root, "OPT", root, "SMART", D(100), D("0.01"), None if penny else D("3.00"), None if penny else D("0.05"),
        "american", "physical", None, "America/New_York", f"100 shares of {root}", CHAINS_FROM,
    )


PRODUCTS: Dict[str, Product] = {p.trading_class: p for p in (
    _future("ES", "SPX", "50", "0.25", date(2010, 1, 1)),
    _future("MES", "SPX", "5", "0.25", date(2019, 5, 6)),
    _future("NQ", "NDX", "20", "0.25", date(2010, 1, 1)),
    _future("MNQ", "NDX", "2", "0.25", date(2019, 5, 6)),
    _future("RTY", "RUT", "50", "0.10", date(2017, 7, 10)),
    _future("M2K", "RUT", "5", "0.10", date(2019, 5, 6)),
    _index_option("SPX", "SPX", "0.05", "3.00", "0.10", "am", date(2010, 1, 1)),
    _index_option("SPXW", "SPX", "0.05", "3.00", "0.10", "pm", date(2010, 1, 1)),
    _index_option("SPXO", "SPX", "0.05", "3.00", "0.10", "am", date(2026, 11, 9)),
    _index_option("XSP", "XSP", "0.01", None, None, "pm", date(2010, 1, 1)),
    *(_equity_option(root) for root in EQUITY_ROOTS),
)}


def product_version(trading_class: str, on: date) -> Optional[Product]:
    """The product row of `trading_class` valid on `on`, None if none is."""
    product = PRODUCTS.get(trading_class)
    if product is None or on < product.valid_from or (product.valid_to and on > product.valid_to):
        return None
    return product


# ---------------------------------------------------------------- keys

def canonical_decimal(value: Decimal) -> str:
    """quant-trading's `_canonical_decimal`: no exponent, no trailing zeros."""
    return format(value.normalize(), "f")


def contract_key(product: Product, expiry: date, right: Optional[str] = None,
                 strike: Optional[Decimal] = None, multiplier: Optional[Decimal] = None) -> str:
    """quant-trading's `Contract.key` of a future or an option of `product`."""
    parts = [product.sec_type, product.exchange, product.trading_class, "USD", expiry.strftime("%Y%m%d")]
    if right is not None and strike is not None:
        parts += [right, canonical_decimal(strike)]
    mult = product.multiplier if multiplier is None else multiplier
    if product.sec_type == "OPT" and mult != D(100):
        parts.append(f"x{canonical_decimal(mult)}")  # an adjusted deliverable
    return ":".join(parts)


def occ_symbol(root: str, expiry: date, right: str, strike: Decimal) -> str:
    """The 21-character OSI symbol, as OCC and IBKR's `localSymbol` write it:
    the root padded to six, yymmdd, C or P, the strike in thousandths on
    eight digits."""
    thousandths = int((strike * 1000).to_integral_value())
    return f"{root:<6}{expiry:%y%m%d}{right}{thousandths:08d}"


# --------------------------------------------------------- futures rule

def third_friday(year: int, month: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(4 - first.weekday()) % 7 + 14)


@lru_cache(maxsize=1)
def _nyse_sessions() -> frozenset:
    import pandas_market_calendars as mcal

    schedule = mcal.get_calendar("NYSE").schedule("2000-01-01", f"{date.today().year + 3}-12-31")
    return frozenset(schedule.index.date)


def quarterly_expiry(year: int, month: int, sessions: Optional[frozenset] = None) -> date:
    """The final settlement day of a quarterly index future: the third
    Friday, or the NYSE session before it when the Friday is a holiday."""
    sessions = _nyse_sessions() if sessions is None else sessions
    day = third_friday(year, month)
    while day not in sessions:
        day -= timedelta(days=1)
    return day


#: How long before its expiry a quarterly contract is taken as listed.
LISTED_BEFORE_EXPIRY = timedelta(days=365)


def quarterly_expiries(first: date, last: date, sessions: Optional[frozenset] = None) -> List[date]:
    """Every quarterly expiry from `first` to `last`, both included."""
    out = []
    for year in range(first.year, last.year + 1):
        for month in (3, 6, 9, 12):
            expiry = quarterly_expiry(year, month, sessions)
            if first <= expiry <= last:
                out.append(expiry)
    return out


# ------------------------------------------------------ OCC adjustments

#: OCC marks an adjusted option series by a digit in its root, before or
#: after the old one (AAPL1, 2AAPL), or on another name after a merger (APC
#: became OXY1). No standard option root of the chains has a digit (M2K is a
#: future's): the tickers of options-chain-snapshot, SPX, SPXW, SPXO, XSP.
_ADJUSTED_ROOT = re.compile(r"\d")


def is_adjusted_root(root: str) -> bool:
    return bool(_ADJUSTED_ROOT.search(root))


@dataclass(frozen=True)
class OccMemo:
    """An OCC Information Memo announcing a contract adjustment, read by hand
    on infomemo.theocc.com and copied here: OCC's website terms forbid reading
    it with a program (docs/refdata.md, "OCC adjustments")."""

    number: int  # the memo's number, "#47369"
    roots: Tuple[str, ...]  # the adjusted roots it names ("NEW SYMBOLS")
    effective: date  # "Effective Date" of the contract adjustment
    subject: str  # the memo's subject line, to find it again


#: The adjustment memos of the roots seen in the chains. Empty: no adjusted
#: root has been seen (the chains of 2026-09-12 to 2026-12-14 have none).
OCC_MEMOS: Tuple[OccMemo, ...] = ()


def unexplained_adjusted_roots(first_seen: Dict[str, date],
                               memos: Sequence[OccMemo] = OCC_MEMOS) -> Dict[str, str]:
    """The adjusted roots of `first_seen` (root: the first day a chain showed
    it) no memo accounts for, each with why: no memo names it, or the memo's
    adjustment takes effect after the root was already seen (a wrong memo
    number or date copied)."""
    by_root = {root: memo for memo in memos for root in memo.roots}
    out = {}
    for root, seen in sorted(first_seen.items()):
        if not is_adjusted_root(root):
            continue
        memo = by_root.get(root)
        if memo is None:
            out[root] = f"seen from {seen}, no OCC memo names it"
        elif seen < memo.effective:
            out[root] = f"seen from {seen}, before memo #{memo.number} takes effect on {memo.effective}"
    return out


@dataclass(frozen=True)
class Split:
    """A split of an option class's underlying (prices.splits)."""

    root: str
    effective: date
    ratio: float  # new shares per old share

    @property
    def keeps_the_contract(self) -> bool:
        """A whole number of new shares per old one: OCC divides the strikes
        and multiplies the positions, the root and the 100 shares stay
        (memo #47369). Any other ratio changes the deliverable."""
        return self.ratio >= 2 and abs(self.ratio - round(self.ratio)) < 1e-6


def unexplained_splits(splits: Sequence[Split], memos: Sequence[OccMemo] = OCC_MEMOS) -> List[Split]:
    """The splits that change the deliverable and that no memo of the same
    effective date names an adjusted root of theirs for (AAPL1, 2AAPL)."""
    return [s for s in splits if not s.keeps_the_contract and not any(
        memo.effective == s.effective and s.root in {_ADJUSTED_ROOT.sub("", root) for root in memo.roots}
        for memo in memos)]


# ------------------------------------------------------ dated versions

def ensure_no_overlap(conn: psycopg.Connection, schema: str, table: str, key: Sequence[str]) -> None:
    """Adds, once, the constraint that no two rows of the same `key` are
    valid on the same day: their [valid_from, valid_to] ranges (NULL valid_to
    open-ended) may not overlap. btree_gist is a trusted extension: the
    database's owner can create it."""
    name = f"{table}_no_overlap"
    exists = conn.execute(
        "SELECT 1 FROM pg_constraint WHERE conname = %s AND conrelid = %s::regclass",
        (name, f"{schema}.{table}"),
    ).fetchone()
    if exists:
        return
    conn.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    conn.execute(
        sql.SQL(
            "ALTER TABLE {}.{} ADD CONSTRAINT {} EXCLUDE USING gist ({}, "
            "daterange(valid_from, valid_to, '[]') WITH &&)"
        ).format(
            sql.Identifier(schema), sql.Identifier(table), sql.Identifier(name),
            sql.SQL(", ").join(sql.SQL("{} WITH =").format(sql.Identifier(k)) for k in key),
        )
    )
