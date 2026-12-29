"""Implied vols, forwards and discounts of the stored option chains.

Computed at ingestion from `options.chain_snapshot`, which stays untouched,
into `options.chain_iv`: one row per kept quote and per day (quant-modeling
WP 31, §4). Yahoo's own `implied_volatility` is backed out at r = q = 0 and
is not used. An implied vol here is the sigma Black-76 maps to the quote's
European price against the expiry's forward F and discount DF: a quoting
convention, which needs F and DF and no model of the dynamics.

Per day, in this order:

1. **The European chains** (^SPX's SPX, SPXO and SPXW roots, ^XSP): each
   (root, expiry) gets a free parity fit, C - P = DF F - DF K, robust and
   weighted by the spreads (options/parity.py).
2. **The day's discount curve**, from the free fits whose slope is reliable
   (options/rates.py), each at the years from the premium's payment to the
   exercise's, not from the trade to the expiry (`payment_years`, #111). When there are too few, as on every day stored before
   SPX was captured, the curve is built the same way from the end-of-day
   index chains of the same session in `options.chain_history` (ThetaData,
   `parity_history`, #93). They are loaded the next morning: until then, and
   without them, the curve falls back to FRED (SOFR, then the Treasury
   constant-maturity yields, the last ones published by the session's close:
   `published_before`, #131), and every quote of the day is flagged
   `rate_fallback`.
3. **Every European expiry is refitted with DF from the curve**, so F alone
   comes from its own parity: on a short expiry, the free slope's error on DF
   is tens of points of rate. The free DF stays in `chain_iv_expiries`.
   DF is the curve's at the expiry's own `payment_years`; the vols keep T.
4. **The American chains** (ETFs and stocks): DF from the same curve, from the
   premium's payment to the strike's; F from carry over the years between two
   payments of shares (`share_payment_years`, #111),
   `(S - PV(dividends)) exp((r - q) T)` with r and q per year of T, with the
   discrete cash dividends projected from prices.dividends for every ticker
   that has a history, index ETFs included (a regular payer's last year, grown
   by its growth on the year before; else the last amount, at the last observed
   frequency: see `dividend_schedule`), and the continuous trailing yield of
   prices.dividend_yields as the fallback (see `carry_of`). Near the money, the parity forward K + (C - P) / DF is kept as
   a diagnostic: its gap from the carry forward measures the spot's
   asynchrony (SPY's options close at 16:15, its stored close is 16:00's), and
   its dispersion rejects an expiry with inconsistent quotes (SPY's
   end-of-quarter expiries). The parity bounds of each pair are taken at the
   spot that forward implies, not at the close: the gap is the expiry's, and
   not a defect of its quotes (#117).
5. **Per quote**: one side per strike, the OTM one (puts below F, calls at or
   above it), both within |ln K/F| < 0.02 for the call/put diagnostic, the
   side not used flagged `not_otm`. The ITM side outside that band is not
   stored here (the raw chain keeps it). The price is the bid/ask mid; an
   American mid is de-Americanized on a Leisen-Reimer tree
   (options/american.py); Black-76 is inverted by Jäckel's Let's Be Rational.

The cash dividends an American forward was built from are stored in
`chain_iv_dividends`, one row per dividend up to the ticker's last accepted
expiry, so that a consumer pricing with discrete dividends uses the schedule
the market forwards were computed with (quant-modeling WP 33, #41). A
dividend is paid at the open (09:30 New York) of its ex-date, its `ttm`
counted like the expiries' from the valuation time; the forward of an expiry
of maturity T and implied rate r is

    F(T) = (S - sum over ttm_i <= T of amount_i exp(-r ttm_i)) / DF(T)^c,

c = carry_ttm / discount_ttm, which is 1 since 28 May 2024 (F is the
numerator when discount_ttm is 0), and `ttm_i <= T` holds exactly when the
ex-date is on or before the expiry.
The parity branch (^SPX, ^XSP) and the continuous-yield fallback write none.

Flags, never silent drops: a quote that fails a check is stored with a bit
set in `flags` (see `Flag`) and its consumer decides. A strike that no listed
contract can have (`options/strikes.py`, #124) is a corrupt row: it enters no
parity fit and gets no implied vol, so `off_grid_strike` always comes with
`iv_failed`, which the consumers' filters already exclude. An expiry whose forward
cannot be computed at all has no quote rows; `chain_iv_expiries` says why.

A ticker whose raw chain is not empty but keeps no quote at all is
**unusable** that day: it gets no row in `chain_iv_loads`, since consumers
read a registered load as authoritative and an empty one would hide what
they can fall back on (#36: quant-modeling took SPY's surface from an empty
^SPX load). Its expiries stay, with their rejection reasons. It is logged as
an error, and the run fails when it computed the latest stored snapshot day
and that day has one, once every day is written: a broken capture is noticed
the day it happens, not on every later run that recomputes the older days of
its lookback (an unregistered ticker makes its day due again), nor on a run
whose last day is older than the latest snapshot.

A European ticker is checked against the stored index close: the median
of ln(F DF / S) over its accepted expiries up to 30 days, where F DF is the
spot less a few basis points of dividends, must stay within 50 bp of zero
(`SPOT_CHECK_BP`). A chain that fails is of another moment than the close:
every expiry is rejected (`spot_mismatch`) and the ticker is unusable. The
history keeps such a chain and flags it (`DayInputs.keep_spot_mismatch`, #113).

**Holidays** (#54). A snapshot dated a day that is not an NYSE session holds
the previous session's quotes for the ETFs and stocks, but not for the
index options: on Thanksgiving 2026, Yahoo's SPX and XSP quotes put the index
63 bp above the previous close, a later quote. The European tickers are not
computed on such a day (`non_session_day`, not registered, a warning and not
an error), and the day's curve then comes from that session's index chains in
`options.chain_history`, or from FRED.

Times: `ttm` is in years, ACT/365F, from the close of the NYSE session the
chain's quotes are from (the snapshot runs after the close; a holiday's
snapshot holds the previous session's quotes) to the settlement: 09:30 New
York on the expiry date for the AM-settled SPX and SPXO roots, 16:00 for every
other.

Runs and backfill: a routine run recomputes the days of its window whose
snapshot changed since they were computed, that were computed by another
method version (`method_version`), or whose curve came from FRED and whose session's index
chains have been loaded into `options.chain_history` since. `ingest run options-chain-iv --full` recomputes every
stored day, whatever its state: the deliberate command after a method change.

Thresholds (spread, ticks, maturity, parity dispersion) are starting values,
to be fixed by the literature review of WP 31 (lot L0, §6-§7).
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time as clock, timedelta
from typing import Dict, Iterator, List, Optional, Sequence, Set, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pandas_market_calendars as market_calendars
import psycopg
import pyarrow as pa
from psycopg import sql

from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode
from ..options import american, black, option_store, parity, rates, strikes
from .options_chain import REGISTRY_TABLE as SNAPSHOT_REGISTRY

logger = logging.getLogger("data_ingest.options_chain_iv")

#: Version of the method. Bump it when a change alters any stored number:
#: routine runs then recompute the days they touch, and `--full` the rest.
#: Version 7 (#114) changed the parity outliers of the European chains.
#: Version 8 (#111) counts the discounting from payment to payment: the
#: European chains', so the curve moves, and the American chains'.
#: Version 9 reads on FRED only what was published by the close (#131) and
#: computes SPXO, whose expiries add nodes to the curve (#130), and leaves the
#: strikes no listed contract can have out of every fit (#124).
#: Version 10 (#117) takes the American parity bounds at the spot the expiry's
#: own quotes imply: bit 16 and `n_bound_violations` of the American chains.
METHOD_VERSION = 10
#: The last version that changed a number of an American ticker. Their rows
#: carry it, so a change of the European chains alone does not send the ETFs'
#: history, hours of trees, through a recomputation that gives the same rows.
#: A change that alters an American number sets it to METHOD_VERSION: the
#: curve is one, so any change of it does. They jumped from 6 to 8 (#111).
AMERICAN_METHOD_VERSION = 10

#: Tickers whose options are European, with the close standing for their
#: underlying in prices.sp500_daily and its scale.
EUROPEAN_UNDERLYING = {"^SPX": ("^GSPC", 1.0), "^XSP": ("^GSPC", 0.1)}
#: The source of `options.chain_history` whose index chains give the curve of a
#: day without its own (#93): the only one that covers the snapshot's days.
HISTORY_SOURCE = "thetadata"
HISTORY_TABLE, HISTORY_LOADS_TABLE = "chain_history", "chain_history_loads"
#: The current vintage of the FRED series of the fallback curve.
FRED_TABLE = "macro.fred_series_latest"
#: How far back the last value of a daily series is looked for first.
FRED_RECENT_DAYS = 31
#: Settlement of each root: AM (09:30 New York on the expiry date) or PM
#: (16:00). An equity's root is its ticker, PM-settled. A European root not
#: listed here is rejected until its settlement is known. SPXO, the AM-settled
#: weeklies listed since 9 November 2026, "expire at the open of trading on
#: their expiration date" and settle to SET, as SPX does (Cboe, "Cboe Introduces
#: A.M.-Settled Weekly Options on the S&P 500 Index", 9 November 2026; #130).
SETTLEMENT = {"SPX": "am", "SPXO": "am", "SPXW": "pm", "XSP": "pm"}

#: Both sides are kept within this |ln K/F|, for the call/put diagnostic.
BOTH_SIDES_BAND = 0.02
#: Relative spread above which a quote is flagged `wide_spread` (§6: 50 %).
WIDE_SPREAD = 0.50
#: Maturity under which a quote is flagged `short_maturity` (§6: 7 days).
SHORT_MATURITY = 7.0 / 365.0
#: A European expiry whose parity residuals spread wider than this many
#: times its median parity half-band is rejected...
MAX_PARITY_DISPERSION = 1.0
#: ...and so is one where more than this share of pairs break the bounds.
MAX_BOUND_VIOLATIONS = 0.5
#: ...and so is one whose half-band is wider than this fraction of its
#: forward (#85): the dispersion rule scales with the spread, so it accepts
#: almost any very wide-spread expiry, and no forward is known better than
#: the quotes that imply it. Such an expiry gives no curve node either. 2 %
#: is measured, not published: over the 13 parity days of 2026-11-27 to
#: 2026-12-18 the accepted expiries are at 109 bp or less, but ^SPX 2030-12
#: and 2031-12 at 383 to 757 bp, and 205 bp is the geometric middle of that
#: gap. Over 304 days of options.chain_history (2010-2026), a long forward
#: extrapolated from better quoted ones misses them by about 24 bp (robust
#: deviation) for half-bands of 50 to 200 bp, and by twice that above. It
#: drops 1.3 % of those days' expiries, nearly all beyond six months, and 15
#: of 1,014 in March and April 2020.
MAX_RELATIVE_HALF_BAND = 0.02
#: The European chains' check against the index close (#54): over the
#: accepted expiries up to this maturity, the median of ln(F DF / S) must be
#: within this many basis points of zero. F DF is the spot less the dividends
#: to the expiry, a few basis points on a month; the quotes' asynchrony with
#: the 16:00 close moved it by up to 22 bp on the sessions of December 2026,
#: a quote taken after the index moved (2026-11-26) by 63.
SPOT_CHECK_MATURITY = 30.0 / 365.0
SPOT_CHECK_BP = 50.0
#: American diagnostics: the band around the carry forward where the parity
#: forward is measured, and the fewest pairs it needs.
AMERICAN_PARITY_BAND = 0.05
AMERICAN_MIN_PAIRS = 3
#: An American expiry whose parity forwards spread wider than this many
#: times their median half-band is rejected (SPY's end-of-quarter expiries:
#: 3.5-5 $ of dispersion against 0.4 $ on the monthlies).
AMERICAN_MAX_DISPERSION = 1.0
#: Dividends: the most ex-dates the frequency is measured on, and how many
#: gaps without one end a dividend history.
DIVIDEND_HISTORY = 5
DIVIDEND_STOPPED_AFTER = 2.0
#: The year a projected dividend is shifted by: 52 weeks, which keeps the
#: weekday and, within the options' three years, the week of the quarter
#: (SPY's third Friday).
DIVIDEND_YEAR = timedelta(weeks=52)
#: A year's growth, or a last payment against its year-ago one less that
#: growth, beyond this factor either way is a change of level, not a season
#: (NVDA's 0.01 to 0.25 in 2026): the last amount is then repeated flat.
DIVIDEND_MAX_CHANGE = 1.5

NEW_YORK = ZoneInfo("America/New_York")
_NYSE = market_calendars.get_calendar("NYSE")
_SECONDS_PER_YEAR = 365.0 * 86400.0


#: Weekdays the exchanges closed at short notice while payments were made:
#: 29 and 30 October 2012 (Hurricane Sandy), 5 December 2018 and 9 January
#: 2025 (days of mourning). Sources: docs/short-end-curve.md (#111).
SETTLED_CLOSURES = (date(2012, 10, 29), date(2012, 10, 30), date(2018, 12, 5), date(2025, 1, 9))


def _payment_calendar() -> np.busdaycalendar:
    """The days a cash payment can be made: the NYSE's sessions, plus
    `SETTLED_CLOSURES`, less the two
    bank holidays it trades on, Columbus Day (the second Monday of October) and
    Veterans Day (11 November, or the Monday after a Sunday; on a Saturday, the
    banks open that Friday: the Federal Reserve's release K.8).

    FINRA, Information Notice of 1 December 2020: the exchanges are open on
    both, and neither is a settlement date. It speaks of securities; no text
    read says it of index options, but their quotes do: regressing ^SPX's
    parity discounts on r times the days these two holidays add gives 1.55
    (0.36), sessions of 2010-2026 with r above 2 %, where 1 is a holiday that
    delays the payment and 0 one that does not (#111, docs/short-end-curve.md).
    Any other day the exchange closes is assumed to move no cash, Good Friday
    included. A next unscheduled closure must be added by hand."""
    years = np.arange("1990", "2101", dtype="datetime64[Y]")
    october, november = years + np.timedelta64(9, "M"), years + np.timedelta64(10, "M")
    columbus = np.busday_offset(october.astype("datetime64[D]"), 1, roll="forward", weekmask="Mon")
    veterans = november.astype("datetime64[D]") + np.timedelta64(10, "D")
    veterans = np.where(np.is_busday(veterans, weekmask="Sun"), veterans + np.timedelta64(1, "D"), veterans)
    closed = np.array(_NYSE.holidays().holidays, dtype="datetime64[D]")
    closed = np.setdiff1d(closed, np.array(SETTLED_CLOSURES, dtype="datetime64[D]"))
    return np.busdaycalendar(holidays=np.concatenate([closed, columbus, veterans]))


_PAYMENTS = _payment_calendar()

#: The business days a trade in shares takes to settle, by the first day of
#: each rule: three, two from 5 September 2017, one from 28 May 2024. The
#: compliance dates of SEC Rule 15c6-1(a), which OCC Rule 903 follows for the
#: shares delivered on an exercise (82 FR 29598, 29 June 2017; 89 FR 5069,
#: 25 January 2024).
SHARE_SETTLEMENT = ((date.min, 3), (date(2017, 9, 5), 2), (date(2024, 5, 28), 1))


def method_version(ticker: str) -> int:
    """The version of the method a ticker's rows are computed by."""
    return METHOD_VERSION if ticker in EUROPEAN_UNDERLYING else AMERICAN_METHOD_VERSION


class Flag(enum.IntFlag):
    """Bits of `options.chain_iv.flags`. Part of the contract in
    docs/sources.md: a bit's meaning never changes, new ones are added."""

    NO_BID = 1             # bid missing or zero
    WIDE_SPREAD = 2        # (ask - bid) / mid above WIDE_SPREAD
    BELOW_TWO_TICKS = 4    # mid under two ticks of its product
    STALE = 8              # same bid and ask as the previous snapshot, no trade since
    PARITY_OUTLIER = 16    # its strike's pair breaks parity (parity.outliers; American: _american_bounds)
    EXPIRY_REJECTED = 32   # its expiry failed the parity checks (chain_iv_expiries says why)
    IV_FAILED = 64         # no implied vol: price outside Black's range, or no mid
    NOT_OTM = 128          # the ITM side, kept within BOTH_SIDES_BAND for the diagnostic only
    SHORT_MATURITY = 256   # under SHORT_MATURITY
    RATE_FALLBACK = 512    # DF from the FRED fallback, not from the session's European parity
    SPOT_MISMATCH = 1024   # history only: the chain is of another moment than the stored close (#113)
    OFF_GRID_STRIKE = 2048  # no listed contract has this strike (options/strikes.py): the row is corrupt (#124)


EXPIRIES_TABLE = "chain_iv_expiries"
LOADS_TABLE = "chain_iv_loads"
DIVIDENDS_TABLE = "chain_iv_dividends"

EXPIRY_COLUMNS = (
    Column("date", "DATE", nullable=False),
    Column("ticker", "TEXT", nullable=False),
    Column("expiry", "DATE", nullable=False),
    Column("root", "TEXT", nullable=False),
    Column("exercise", "TEXT", nullable=False),
    Column("ttm", "DOUBLE PRECISION"),
    Column("forward", "DOUBLE PRECISION"),
    Column("discount", "DOUBLE PRECISION"),
    Column("forward_source", "TEXT"),  # parity | carry
    Column("discount_source", "TEXT"),  # parity | parity_history | fred
    Column("implied_rate", "DOUBLE PRECISION"),  # -ln(DF) / T
    Column("implied_yield", "DOUBLE PRECISION"),  # r - ln(F / S) / T, S the stored close
    #: The years DF discounts over, from the premium's payment to the
    #: exercise's: payment_years, or share_payment_years for an American
    #: expiry. -ln(DF) / discount_ttm is the curve's zero rate where
    #: discount_ttm > 0; it is 0, and DF 1, when both payments fall on one day.
    Column("discount_ttm", "DOUBLE PRECISION"),
    #: American: the years the spot is carried over to the forward, from the
    #: payment of shares bought at the session to that of the exercise.
    Column("carry_ttm", "DOUBLE PRECISION"),
    Column("spot", "DOUBLE PRECISION"),
    Column("free_discount", "DOUBLE PRECISION"),  # European: the expiry's own parity DF
    Column("free_discount_se", "DOUBLE PRECISION"),
    Column("parity_forward", "DOUBLE PRECISION"),  # American: median K + (C - P) / DF near the money
    Column("carry_forward_gap", "DOUBLE PRECISION"),  # American: parity_forward - forward
    Column("parity_dispersion", "DOUBLE PRECISION"),
    Column("parity_half_band", "DOUBLE PRECISION"),
    Column("n_pairs", "INTEGER"),
    Column("n_bound_violations", "INTEGER"),
    Column("n_quotes", "INTEGER"),
    Column("status", "TEXT", nullable=False),  # accepted | rejected
    Column("rejection_reason", "TEXT"),
    Column("method_version", "INTEGER", nullable=False),
)
EXPIRY_KEY = ("date", "ticker", "expiry", "root")

LOAD_COLUMNS = (
    Column("ticker", "TEXT", nullable=False),
    Column("date", "DATE", nullable=False),
    Column("loaded_at", "TIMESTAMPTZ", nullable=False),
    Column("row_count", "INTEGER", nullable=False),
    Column("checksum", "TEXT"),
    Column("method_version", "INTEGER", nullable=False),
    Column("valuation_time", "TIMESTAMPTZ"),
    Column("curve_source", "TEXT"),
    Column("curve_date", "DATE"),
    Column("spot_date", "DATE"),
    Column("dividend_date", "DATE"),
    #: How the American forwards carry dividends: discrete (their schedule
    #: in chain_iv_dividends), yield (the trailing yield), none; NULL for a
    #: European ticker, whose forward comes from its parity.
    Column("dividend_source", "TEXT"),
    #: The ticker's rows in chain_iv_dividends that day.
    Column("dividend_count", "INTEGER"),
)

DIVIDEND_COLUMNS = (
    Column("date", "DATE", nullable=False),
    Column("ticker", "TEXT", nullable=False),
    Column("ex_date", "DATE", nullable=False),
    Column("amount", "DOUBLE PRECISION", nullable=False),  # per share, in the option's currency
    Column("projected", "BOOLEAN", nullable=False),  # projected, or a stored (announced) one
    Column("ttm", "DOUBLE PRECISION", nullable=False),  # valuation time to 09:30 New York on ex_date
    Column("method_version", "INTEGER", nullable=False),
)
DIVIDEND_KEY = ("date", "ticker", "ex_date")

#: The columns of a chain_iv row the registry's checksum covers, in order.
_CHECKSUM_COLUMNS = (
    "expiry", "root", "option_type", "strike", "ttm", "mid", "bid", "ask", "rel_spread",
    "exercise", "forward", "discount", "forward_source", "price_european",
    "early_exercise_premium", "implied_vol", "log_moneyness", "vega", "flags", "method_version",
)


@dataclass
class _Day:
    """What one day's computation hands to `after_write`."""

    day: date
    expiries: pd.DataFrame
    loads: List[dict] = field(default_factory=list)
    #: Tickers with raw quotes that day but no kept quote: not registered.
    unusable: List[str] = field(default_factory=list)
    #: Tickers deliberately not computed that day, with the reason: not
    #: registered either, but expected, so not an error (#54).
    withheld: Dict[str, str] = field(default_factory=dict)
    #: The dividend schedules of the registered discrete-dividend tickers.
    dividends: pd.DataFrame = field(default_factory=lambda: _empty(DIVIDEND_COLUMNS))


class OptionsChainIV(Source):
    name = "options-chain-iv"
    description = "Implied vols, forwards and discounts of the stored option chains (computed)"
    write_mode = WriteMode.SNAPSHOT
    inputs = ("options-chain-snapshot", "sp500-prices", "dividend-yields", "equity-dividends", "equity-splits")
    lookback_days = 5
    catch_up_on = "date"

    table = TableSpec(
        schema="options",
        name="chain_iv",
        columns=(
            Column("date", "DATE", nullable=False),
            Column("ticker", "TEXT", nullable=False),
            Column("expiry", "DATE", nullable=False),
            Column("root", "TEXT", nullable=False),
            Column("option_type", "TEXT", nullable=False),
            Column("strike", "DOUBLE PRECISION", nullable=False),
            Column("ttm", "DOUBLE PRECISION", nullable=False),
            Column("mid", "DOUBLE PRECISION"),
            Column("bid", "DOUBLE PRECISION"),
            Column("ask", "DOUBLE PRECISION"),
            Column("rel_spread", "DOUBLE PRECISION"),
            Column("exercise", "TEXT", nullable=False),  # european | american
            Column("forward", "DOUBLE PRECISION", nullable=False),
            Column("discount", "DOUBLE PRECISION", nullable=False),
            Column("forward_source", "TEXT", nullable=False),  # parity | carry
            Column("price_european", "DOUBLE PRECISION"),
            Column("early_exercise_premium", "DOUBLE PRECISION"),
            Column("implied_vol", "DOUBLE PRECISION"),
            Column("log_moneyness", "DOUBLE PRECISION", nullable=False),
            Column("vega", "DOUBLE PRECISION"),
            Column("flags", "INTEGER", nullable=False),
            Column("method_version", "INTEGER", nullable=False),
        ),
        primary_key=("date", "ticker", "expiry", "root", "option_type", "strike"),
        indexes=(("ticker", "date"),),
        snapshot_key=("ticker", "date"),
    )

    def __init__(self) -> None:
        self._pending: Optional[_Day] = None

    def fetch(self, window: Window) -> pd.DataFrame:
        raise TypeError(f"{self.name} is computed from stored tables: run it through frames(db, window)")

    # ------------------------------------------------------------ tables

    def _qualified(self, name: str) -> sql.Composed:
        return sql.SQL("{}.{}").format(sql.Identifier(self.table.schema), sql.Identifier(name))

    def ensure_companions(self, conn: psycopg.Connection) -> None:
        """Creates the companion tables, and adds to an existing one the
        nullable columns added since it was created."""
        for name, columns, key in (
            (EXPIRIES_TABLE, EXPIRY_COLUMNS, EXPIRY_KEY),
            (LOADS_TABLE, LOAD_COLUMNS, ("ticker", "date")),
            (DIVIDENDS_TABLE, DIVIDEND_COLUMNS, DIVIDEND_KEY),
        ):
            body = ",\n    ".join([c.ddl() for c in columns] + [f"PRIMARY KEY ({', '.join(key)})"])
            conn.execute(sql.SQL("CREATE TABLE IF NOT EXISTS {} (\n    " + body + "\n)").format(self._qualified(name)))
            for column in columns:
                if column.nullable:
                    conn.execute(sql.SQL("ALTER TABLE {} ADD COLUMN IF NOT EXISTS " + column.ddl()).format(
                        self._qualified(name)))

    def after_write(self, cur: psycopg.Cursor, frame: pd.DataFrame) -> None:
        """Writes the day's expiries, dividends and registry rows with its
        quotes. A ticker the day computed no quote for loses the rows and the
        registry row an earlier run stored for it, so the four tables always
        describe one computation."""
        pending = self._pending
        if pending is None:
            return
        tickers = [load["ticker"] for load in pending.loads] + list(pending.unusable) + list(pending.withheld)
        written = set(frame["ticker"].unique()) if "ticker" in frame else set()
        empty = [t for t in tickers if t not in written]
        if empty:
            for name in (self.table.name, LOADS_TABLE):
                cur.execute(
                    sql.SQL("DELETE FROM {} WHERE date = %s AND ticker = ANY(%s)").format(self._qualified(name)),
                    (pending.day, empty),
                )
        for name, columns, rows in (
            (EXPIRIES_TABLE, EXPIRY_COLUMNS, pending.expiries),
            (DIVIDENDS_TABLE, DIVIDEND_COLUMNS, pending.dividends),
        ):
            cur.execute(
                sql.SQL("DELETE FROM {} WHERE date = %s AND ticker = ANY(%s)").format(self._qualified(name)),
                (pending.day, tickers),
            )
            self._copy(cur, name, columns, rows)
        self._record_loads(cur, pending)

    def _copy(self, cur: psycopg.Cursor, name: str, columns, frame: pd.DataFrame) -> None:
        if frame.empty:
            return
        names = [c.name for c in columns]
        rows = frame[names].astype(object).where(frame[names].notna(), None)
        with cur.copy(
            sql.SQL("COPY {} ({}) FROM STDIN").format(
                self._qualified(name), sql.SQL(", ").join(sql.Identifier(n) for n in names)
            )
        ) as copy:
            for row in rows.itertuples(index=False, name=None):
                copy.write_row(row)

    def _record_loads(self, cur: psycopg.Cursor, pending: _Day) -> None:
        cur.execute("SET LOCAL extra_float_digits = 1")
        cur.execute("SET LOCAL DateStyle = 'ISO, MDY'")
        cur.execute("SET LOCAL TimeZone = 'UTC'")
        row = sql.SQL("ROW({})::text").format(
            sql.SQL(", ").join(sql.SQL("c.{}").format(sql.Identifier(n)) for n in _CHECKSUM_COLUMNS)
        )
        for load in pending.loads:
            cur.execute(
                sql.SQL(
                    "INSERT INTO {loads} (ticker, date, loaded_at, row_count, checksum, method_version, "
                    "valuation_time, curve_source, curve_date, spot_date, dividend_date, "
                    "dividend_source, dividend_count) "
                    "SELECT %(ticker)s, %(date)s, now(), count(c.*), "
                    "md5(string_agg({row}, '|' ORDER BY c.expiry, c.root COLLATE \"C\", "
                    "c.option_type COLLATE \"C\", c.strike)), "
                    "%(method_version)s, %(valuation_time)s, %(curve_source)s, %(curve_date)s, "
                    "%(spot_date)s, %(dividend_date)s, %(dividend_source)s, %(dividend_count)s "
                    "FROM {chain} c WHERE c.ticker = %(ticker)s AND c.date = %(date)s "
                    "ON CONFLICT (ticker, date) DO UPDATE SET loaded_at = EXCLUDED.loaded_at, "
                    "row_count = EXCLUDED.row_count, checksum = EXCLUDED.checksum, "
                    "method_version = EXCLUDED.method_version, valuation_time = EXCLUDED.valuation_time, "
                    "curve_source = EXCLUDED.curve_source, curve_date = EXCLUDED.curve_date, "
                    "spot_date = EXCLUDED.spot_date, dividend_date = EXCLUDED.dividend_date, "
                    "dividend_source = EXCLUDED.dividend_source, dividend_count = EXCLUDED.dividend_count"
                ).format(loads=self._qualified(LOADS_TABLE), row=row, chain=self._qualified(self.table.name)),
                load,
            )

    # -------------------------------------------------------------- days

    def days_to_compute(self, conn: psycopg.Connection, window: Window) -> List[date]:
        """The stored snapshot days of the window to (re)compute: all of
        them with `window.full`, otherwise those not yet computed, computed
        before their snapshot last changed, or by another method version, or
        on FRED's rates before their session's index chains were loaded."""
        if not _table_exists(conn, f"{self.table.schema}.{SNAPSHOT_REGISTRY}"):
            return []
        conditions, params = [], {"version": METHOD_VERSION}
        if not window.full:
            conditions.append(sql.SQL("s.date >= %(start)s AND s.date <= %(end)s"))
            params.update(start=window.start or date.min, end=window.end or date.max)
        computed = _table_exists(conn, f"{self.table.schema}.{LOADS_TABLE}")
        if computed and not window.full:
            conditions.append(sql.SQL(
                "(i.ticker IS NULL OR i.loaded_at < s.loaded_at OR i.method_version <> "
                "CASE WHEN s.ticker = ANY(%(european)s) THEN %(version)s ELSE %(american_version)s END)"
            ))
            params.update(european=list(EUROPEAN_UNDERLYING), american_version=AMERICAN_METHOD_VERSION)
        join = sql.SQL("LEFT JOIN {} i ON i.ticker = s.ticker AND i.date = s.date").format(
            self._qualified(LOADS_TABLE)
        ) if computed else sql.SQL("")
        where = sql.SQL("WHERE ") + sql.SQL(" AND ").join(conditions) if conditions else sql.SQL("")
        query = sql.SQL("SELECT DISTINCT s.date FROM {} s {} {} ORDER BY 1").format(
            self._qualified(SNAPSHOT_REGISTRY), join, where
        )
        days = {r[0] for r in conn.execute(query, params).fetchall()}
        if computed and not window.full:
            days |= self._days_with_a_later_curve(conn, params["start"], params["end"])
        return sorted(days)

    def _days_with_a_later_curve(self, conn: psycopg.Connection, start: date, end: date) -> Set[date]:
        """The days of [start, end] computed on FRED's rates although the index
        chains of their session were loaded into chain_history since."""
        if not _table_exists(conn, f"{self.table.schema}.{HISTORY_LOADS_TABLE}"):
            return set()
        on_fred = conn.execute(
            sql.SQL(
                "SELECT date, min(loaded_at) FROM {} WHERE curve_source = 'fred' AND date BETWEEN %s AND %s GROUP BY date"
            ).format(self._qualified(LOADS_TABLE)), (start, end),
        ).fetchall()
        sessions = {day: valuation_time(day).tz_convert(NEW_YORK).date() for day, _ in on_fred}
        loaded = dict(conn.execute(
            sql.SQL(
                "SELECT date, max(loaded_at) FROM {} WHERE source = %s AND ticker = ANY(%s) AND date = ANY(%s) GROUP BY date"
            ).format(self._qualified(HISTORY_LOADS_TABLE)),
            (HISTORY_SOURCE, list(EUROPEAN_UNDERLYING), sorted(set(sessions.values()))),
        ).fetchall())
        return {day for day, at in on_fred if sessions[day] in loaded and loaded[sessions[day]] > at}

    def frames(self, db, window: Window) -> Iterator[pd.DataFrame]:
        with db.connect() as conn:
            days = self.days_to_compute(conn, window)
            latest = self.latest_snapshot(conn)
        logger.info("%s: %d day(s) to compute", self.name, len(days))
        unusable: Dict[date, List[str]] = {}
        for day in days:
            with db.connect() as conn:
                quotes, pending = compute_day(conn, day, self.table.schema)
            self._pending = pending
            accepted = int((pending.expiries["status"] == "accepted").sum()) if not pending.expiries.empty else 0
            logger.info(
                "%s %s: %d quotes, %d expiries (%d accepted), curve %s",
                self.name, day, len(quotes), len(pending.expiries), accepted,
                pending.loads[0]["curve_source"] if pending.loads else None,
            )
            if pending.unusable:
                unusable[day] = pending.unusable
            if quotes.empty:
                # The runner writes nothing for an empty frame: clear what an
                # earlier computation stored for the day here, in a
                # transaction of its own.
                self._clear(db, quotes)
            yield quotes
        self._pending = None
        if latest in unusable:
            raise RuntimeError(
                f"{self.name} {latest}: no quote kept for {', '.join(unusable[latest])} although "
                f"the raw chain has some; left unregistered (see {self.table.schema}.{EXPIRIES_TABLE})"
            )

    def latest_snapshot(self, conn: psycopg.Connection) -> Optional[date]:
        """The latest day options-chain-snapshot stored, or None."""
        if not _table_exists(conn, f"{self.table.schema}.{SNAPSHOT_REGISTRY}"):
            return None
        return conn.execute(
            sql.SQL("SELECT max(date) FROM {}").format(self._qualified(SNAPSHOT_REGISTRY))
        ).fetchone()[0]

    def _clear(self, db, quotes: pd.DataFrame) -> None:
        with db.connect() as conn:
            if not _table_exists(conn, f"{self.table.schema}.{LOADS_TABLE}"):
                return
            # The first day of a run may be this one: a column added since the
            # tables were created is not there yet.
            self.ensure_companions(conn)
            with conn.cursor() as cur:
                self.after_write(cur, quotes)


# ------------------------------------------------------------------ times


def valuation_time(day: date) -> pd.Timestamp:
    """The close of the last NYSE session on or before `day`, in UTC."""
    schedule = _NYSE.schedule(start_date=day - timedelta(days=14), end_date=day)
    if schedule.empty:
        raise ValueError(f"no NYSE session in the two weeks before {day}")
    return pd.Timestamp(schedule["market_close"].iloc[-1]).tz_convert("UTC")


def settlement_time(expiry: date, settlement: str) -> pd.Timestamp:
    at = clock(9, 30) if settlement == "am" else clock(16, 0)
    return pd.Timestamp(datetime.combine(expiry, at, tzinfo=NEW_YORK)).tz_convert("UTC")


def years_between(start: pd.Timestamp, end: pd.Timestamp) -> float:
    return (end - start).total_seconds() / _SECONDS_PER_YEAR


def payment_years(session: date, expiry: date) -> float:
    """The years an index option's discounting counts, ACT/365F: from the day
    the premium is paid to the day the exercise is, both cash and both the
    business day after, the premium's after the trade, the exercise's after the
    expiry (#111). Whole days, the same for a morning and an afternoon
    settlement of one date; three for a Friday expiry bought on Thursday, one
    for a Monday's bought on Friday. Never negative, but zero when both are paid
    the same day: a one-day expiry before a bank holiday (Friday 11 to Monday
    14 October 2024, both paid on Tuesday), a Saturday expiry of before 2015 on
    its Friday. DF is then 1: do not divide by it unchecked.

    Sources. Premium: Options Industry Council, "Understanding the T+1
    conversion", July 2024. Exercise: "delivery of cash on the business day
    following expiration", Cboe's specification of SPXO. The three, then two,
    business days of before 28 May 2024 (OCC Rule 903) are for options
    delivered in shares; the quotes of 2019-2023 say one here too
    (docs/short-end-curve.md)."""
    paid = np.busday_offset(np.array([session, expiry], dtype="datetime64[D]"), 1, roll="backward", busdaycal=_PAYMENTS)
    return float((paid[1] - paid[0]).astype(int)) / 365.0


def share_settlement(day: date) -> np.datetime64:
    """The day shares traded, or exercised, on `day` are paid and delivered.
    An expiry on a day off counts from the last session before it, and by the
    rule in force on its own date."""
    lag = next(n for since, n in reversed(SHARE_SETTLEMENT) if day >= since)
    return np.busday_offset(np.datetime64(day, "D"), lag, roll="backward", busdaycal=_PAYMENTS)


def share_payment_years(session: date, expiry: date) -> Tuple[float, float]:
    """The years an option on shares counts, ACT/365F (#111, decided on
    2026-12-23), as (discounting, carry):

    - DF runs from the premium's payment, a business day after the trade, to
      the strike's, when the exercised shares are delivered;
    - the forward carries the spot from the payment of shares bought at the
      session to that same delivery.

    The first is longer by what separates the premium's payment from the
    shares': two business days until September 2017, one until 28 May 2024,
    none since.

    Sources: `SHARE_SETTLEMENT` for the shares and for the exercise, delivered
    so many business days after its notice is tendered; `payment_years` for the
    premium. Derived here: that a trade or an exercise follows the rule
    of its own day (the texts give the date of the change, no transition), that
    an option is exercised at its expiry, and the two intervals, from the
    replication: long call, short put, shares sold at the session and strike
    paid against delivery. An expiry beyond a change of rule is counted by the
    new one even at a session that could not know it: one day."""
    premium = np.busday_offset(np.datetime64(session, "D"), 1, roll="backward", busdaycal=_PAYMENTS)
    delivered = share_settlement(expiry)
    return tuple(float((delivered - paid).astype(int)) / 365.0 for paid in (premium, share_settlement(session)))


def dividend_time(valuation: pd.Timestamp, ex_date: date) -> float:
    """Years from the valuation time to the open (09:30 New York) of an
    ex-date: the stock opens without the dividend. Before 16:00 on that day,
    so a dividend whose ex-date is an expiry date is within that expiry,
    whatever the daylight saving between the two."""
    return years_between(valuation, settlement_time(ex_date, "am"))


# ----------------------------------------------------------------- quotes


def tick_size(root: str, price: np.ndarray) -> np.ndarray:
    """The minimum tick of a premium: SPX and SPXW trade in 0.05 under 3 $
    and 0.10 above; XSP and the penny-pilot ETFs in 0.01 at any price;
    other equity options in 0.01 under 3 $ and 0.05 above. A simplification
    of the exchanges' tables, enough for a two-tick floor."""
    price = np.asarray(price, dtype=float)
    if root.startswith("SPX"):
        return np.where(price < 3.0, 0.05, 0.10)
    if root in {"XSP", "SPY", "QQQ", "IWM"}:
        return np.full(price.shape, 0.01)
    return np.where(price < 3.0, 0.01, 0.05)


def _mid_and_spread(bid: np.ndarray, ask: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    valid = np.isfinite(ask) & (ask > 0) & np.isfinite(bid) & (bid >= 0) & (ask >= bid)
    mid = np.where(valid, (np.nan_to_num(bid) + ask) / 2.0, np.nan)
    rel = np.where(valid & (mid > 0), (ask - np.nan_to_num(bid)) / np.where(mid > 0, mid, 1.0), np.nan)
    return mid, rel


@dataclass(frozen=True)
class _Group:
    """The raw quotes of one (ticker, root, expiry), as arrays: a day has two
    hundred of them, and a frame for each costs more than what is computed."""

    ticker: str
    root: str
    expiry: date
    is_call: np.ndarray
    strike: np.ndarray
    bid: np.ndarray
    ask: np.ndarray
    stale: np.ndarray
    #: False for a strike no listed contract can have (#124).
    listed: np.ndarray

    def quotes(self) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """What parity reads: side, strike, bid and ask of the listed quotes."""
        if self.listed.all():
            return self.is_call, self.strike, self.bid, self.ask
        return tuple(a[self.listed] for a in (self.is_call, self.strike, self.bid, self.ask))


def _groups(chain: pd.DataFrame, stale: Optional[np.ndarray] = None, listed: Optional[np.ndarray] = None) -> List[_Group]:
    """The chain's groups, by ticker, root and expiry, each in the chain's
    order. By default no quote is stale, and the strikes are checked."""
    if chain.empty:
        return []
    listed = ~strikes.off_grid_rows(chain) if listed is None else listed
    stale = np.zeros(len(chain), dtype=bool) if stale is None else stale
    is_call = (chain["option_type"] == "call").to_numpy()
    strike, bid, ask = (chain[c].to_numpy(dtype=float) for c in ("strike", "bid", "ask"))
    keys = ["ticker", "root", "expiry"]
    number = chain.groupby(keys, sort=False).ngroup().to_numpy()
    order = np.argsort(number, kind="stable")
    parts = np.split(order, np.flatnonzero(np.diff(number[order])) + 1)
    names = chain[keys].iloc[[part[0] for part in parts]].itertuples(index=False, name=None)
    groups = [_Group(*name, *(a[part] for a in (is_call, strike, bid, ask, stale, listed)))
              for name, part in zip(names, parts)]
    return sorted(groups, key=lambda g: (g.ticker, g.root, g.expiry))


#: One expiry's rows: the arrays and the constants of the stored columns.
_Rows = Dict[str, object]


def _length(rows: Optional[_Rows]) -> int:
    return 0 if rows is None else len(rows["strike"])


def _frame(day: date, parts: List[_Rows]) -> pd.DataFrame:
    """The rows of every expiry, one below the other, in the stored columns."""
    parts = [p for p in parts if _length(p)]
    if not parts:
        return pd.DataFrame()
    lengths = [_length(p) for p in parts]
    columns = {}
    for name in ("date", *parts[0]):
        values = [day] * len(parts) if name == "date" else [p[name] for p in parts]
        if isinstance(values[0], np.ndarray):
            columns[name] = np.concatenate(values)
        elif isinstance(values[0], (float, int, np.number)):
            columns[name] = np.repeat(np.array(values), lengths)
        else:
            columns[name] = np.repeat(np.array(values, dtype=object), lengths)
    return pd.DataFrame(columns)


@dataclass(frozen=True)
class _Expiry:
    """One (ticker, root, expiry)'s forward and what flags its quotes."""

    ttm: float
    forward: float
    discount: float
    exercise: str
    forward_source: str
    base_flags: int
    outlier_strikes: np.ndarray
    carry: Optional[american.Carry] = None


def quote_rows(group: _Group, exp: _Expiry, band: float = BOTH_SIDES_BAND) -> Optional[_Rows]:
    """The quotes of one expiry, with their European price, implied vol and
    flags: the OTM side of every strike, and both sides within `band` of the
    forward (the ITM one flagged NOT_OTM); None when there is none. The stored
    rows take `band` = BOTH_SIDES_BAND; a wider one serves a diagnostic (see
    `_american_diagnostics`)."""
    log_moneyness = np.log(group.strike / exp.forward)
    otm = np.where(group.strike < exp.forward, ~group.is_call, group.is_call)
    keep = otm | (np.abs(log_moneyness) < band)
    if not keep.any():
        return None
    strike, is_call, bid, ask, stale, log_moneyness, otm = (
        a[keep] for a in (group.strike, group.is_call, group.bid, group.ask, group.stale, log_moneyness, otm))

    mid, rel_spread = _mid_and_spread(bid, ask)
    off_grid = strikes.off_grid(group.root, strike)

    premium = np.zeros_like(mid)
    price_european = np.where(off_grid, np.nan, mid)
    if exp.exercise == "american":
        priced = np.isfinite(mid) & (mid > 0) & ~off_grid
        if priced.any():
            result = american.deamericanize(mid[priced], strike[priced], is_call[priced], exp.carry, exp.ttm)
            premium[priced] = result.early_exercise_premium
            price_european[priced] = result.price_european
            # Not converged: the American mid has no σ on the tree.
            price_european[np.flatnonzero(priced)[~result.converged]] = np.nan
        premium[~priced] = np.nan
    vol = black.implied_vol(price_european, exp.forward, strike, exp.ttm, exp.discount, is_call)
    vega = np.where(np.isfinite(vol), black.vega(exp.forward, strike, exp.ttm, np.nan_to_num(vol, nan=1.0), exp.discount), np.nan)

    flags = np.full(len(strike), exp.base_flags, dtype=np.int64)
    flags |= np.where(~np.isfinite(bid) | (bid <= 0), int(Flag.NO_BID), 0)
    flags |= np.where(np.nan_to_num(rel_spread, nan=0.0) > WIDE_SPREAD, int(Flag.WIDE_SPREAD), 0)
    flags |= np.where(np.isfinite(mid) & (mid < 2.0 * tick_size(group.root, mid)), int(Flag.BELOW_TWO_TICKS), 0)
    flags |= np.where(stale, int(Flag.STALE), 0)
    flags |= np.where(np.isin(strike, exp.outlier_strikes), int(Flag.PARITY_OUTLIER), 0)
    flags |= np.where(~np.isfinite(vol), int(Flag.IV_FAILED), 0)
    flags |= np.where(~otm, int(Flag.NOT_OTM), 0)
    flags |= np.where(off_grid, int(Flag.OFF_GRID_STRIKE), 0)
    if exp.ttm < SHORT_MATURITY:
        flags |= int(Flag.SHORT_MATURITY)

    return {
        "ticker": group.ticker,
        "expiry": group.expiry,
        "root": group.root,
        "option_type": np.where(is_call, "call", "put").astype(object),
        "strike": strike,
        "ttm": exp.ttm,
        "mid": mid,
        "bid": bid,
        "ask": ask,
        "rel_spread": rel_spread,
        "exercise": exp.exercise,
        "forward": exp.forward,
        "discount": exp.discount,
        "forward_source": exp.forward_source,
        "price_european": price_european,
        "early_exercise_premium": premium,
        "implied_vol": vol,
        "log_moneyness": log_moneyness,
        "vega": vega,
        "flags": flags,
        "method_version": method_version(group.ticker),
    }


# ------------------------------------------------------------------ inputs


def _read(conn: psycopg.Connection, query: str, params) -> pd.DataFrame:
    with conn.cursor() as cur:
        cur.execute(query, params)
        columns = [d.name for d in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=columns)


def _chain(conn: psycopg.Connection, schema: str, day: date) -> pd.DataFrame:
    return _read(
        conn,
        sql.SQL(
            "SELECT date, ticker, expiry, root, option_type, strike, bid, ask, last_trade_date "
            "FROM {}.chain_snapshot WHERE date = %s"
        ).format(sql.Identifier(schema)),
        (day,),
    )


def _stale(conn: psycopg.Connection, schema: str, session: date, chain: pd.DataFrame) -> np.ndarray:
    """Per quote of `chain`, whose quotes are from `session`: the same bid and
    ask as in the ticker's snapshot of a previous session, and no trade since
    that snapshot's session closed. Unknown, so False, where the last trade
    time is not stored.

    A snapshot dated `d` holds the quotes of the last session on or before
    `d`, so one dated on or after `session` (a holiday's, or a weekend's) is
    of the same session and is skipped: its quotes being unchanged is no
    evidence that they stopped refreshing (#34)."""
    previous = _read(
        conn,
        sql.SQL(
            "SELECT DISTINCT ON (ticker) ticker, date FROM {}.{} WHERE date < %s ORDER BY ticker, date DESC"
        ).format(sql.Identifier(schema), sql.Identifier(SNAPSHOT_REGISTRY)),
        (session,),
    )
    if previous.empty or chain["last_trade_date"].isna().all():
        return np.zeros(len(chain), dtype=bool)
    before = _read(
        conn,
        sql.SQL(
            "SELECT c.ticker, c.date AS previous_date, c.expiry, c.root, c.option_type, c.strike, "
            "c.bid AS previous_bid, c.ask AS previous_ask FROM {}.chain_snapshot c "
            "JOIN unnest(%s::text[], %s::date[]) AS p(ticker, date) ON c.ticker = p.ticker AND c.date = p.date"
        ).format(sql.Identifier(schema)),
        (list(previous["ticker"]), list(previous["date"])),
    )
    key = ["ticker", "expiry", "root", "option_type", "strike"]
    merged = chain[key + ["bid", "ask", "last_trade_date"]].merge(before, on=key, how="left")
    closes = {d: valuation_time(d) for d in merged["previous_date"].dropna().unique()}
    previous_close = merged["previous_date"].map(closes)
    last_trade = pd.to_datetime(merged["last_trade_date"], utc=True)
    same = (merged["bid"] == merged["previous_bid"]) & (merged["ask"] == merged["previous_ask"])
    return (same & last_trade.notna() & previous_close.notna() & (last_trade < previous_close)).to_numpy()


def _closes(conn: psycopg.Connection, tickers: List[str], session: date) -> Dict[str, float]:
    rows = _read(
        conn, "SELECT ticker, close FROM prices.sp500_daily WHERE ticker = ANY(%s) AND date = %s", (tickers, session)
    ) if _table_exists(conn, "prices.sp500_daily") else pd.DataFrame(columns=["ticker", "close"])
    return {r.ticker: float(r.close) for r in rows.itertuples() if r.close is not None}


def _yields(conn: psycopg.Connection, tickers: List[str], day: date) -> Dict[str, Tuple[date, float]]:
    if not _table_exists(conn, "prices.dividend_yields"):
        return {}
    rows = _read(
        conn,
        "SELECT DISTINCT ON (ticker) ticker, date, trailing_yield FROM prices.dividend_yields "
        "WHERE ticker = ANY(%s) AND date <= %s AND trailing_yield IS NOT NULL ORDER BY ticker, date DESC",
        (tickers, day),
    )
    return {r.ticker: (r.date, float(r.trailing_yield)) for r in rows.itertuples()}


def _dividend_history(conn: psycopg.Connection, tickers: List[str], session: date,
                      schema: str = "prices") -> Dict[str, pd.DataFrame]:
    """Each ticker's cash dividends known at `session`, per share as counted
    that day. prices.dividends is fed on the ex-date and does not say when a
    dividend was announced, so a later ex-date is not read: recomputing an
    old day would otherwise see dividends unknown then (#87). Its amounts are
    per share as counted on the ex-date: a split since divides them."""
    if not _table_exists(conn, f"{schema}.dividends"):
        return {}
    rows = _read(
        conn,
        sql.SQL("SELECT ticker, ex_date, amount FROM {}.dividends WHERE ticker = ANY(%s) AND ex_date <= %s "
                "ORDER BY ticker, ex_date").format(sql.Identifier(schema)),
        (tickers, session),
    )
    if rows.empty:
        return {}
    if _table_exists(conn, f"{schema}.splits"):
        splits = _read(
            conn,
            sql.SQL("SELECT ticker, date, ratio FROM {}.splits WHERE ticker = ANY(%s) AND date <= %s "
                    "AND ratio > 0").format(sql.Identifier(schema)),
            (tickers, session),
        )
        for split in splits.itertuples():
            before = (rows["ticker"] == split.ticker) & (rows["ex_date"] < split.date)
            rows.loc[before, "amount"] /= split.ratio
    return {t: g.reset_index(drop=True) for t, g in rows.groupby("ticker")}


def published_before(session: date) -> date:
    """The rates of FRED_NODES dated strictly before this day were public at
    the close of `session` (#131). A series is dated the day the rate is for:

    - SOFR comes out the next business day, about 8:00 New York, and neither
      on nor for a day SIFMA recommends a full closure (New York Fed,
      "Additional Information about Reference Rates");
    - the Treasury publishes its par yields, the DGS series, by 18:00 of
      their own day, after the close ("Treasury Yield Curve Methodology").
      FRED copies them from the Fed's H.15, 16:15 the business day after.

    So a value is read from the first business day after its date, for both.
    That is `session` itself, but on Columbus Day and Veterans Day, when the
    exchange trades and no SOFR comes out: Friday's is published on Tuesday,
    and Monday's session reads Thursday's. The Treasury's Friday yields were
    public by then; one rule for all keeps the curve's points of one date."""
    return np.busday_offset(np.datetime64(session, "D"), 0, roll="backward", busdaycal=_PAYMENTS).item()


def _fred(conn: psycopg.Connection, session: date) -> Dict[str, Tuple[date, float]]:
    """The last value of each series of the fallback curve that was public at
    the close of `session`: (date, percent)."""
    if not _table_exists(conn, FRED_TABLE):
        return {}
    query = sql.SQL("SELECT DISTINCT ON (series_id) series_id, date, value FROM {} WHERE series_id = ANY(%s) "
                    "AND date < %s AND date >= %s AND value IS NOT NULL ORDER BY series_id, date DESC").format(
        sql.Identifier(*FRED_TABLE.split(".")))
    names, before = list(rates.FRED_NODES), published_before(session)
    # The view sorts every vintage of what it is asked for: thirty years of
    # daily rates for the last one. It is nearly always in the last weeks.
    found: Dict[str, Tuple[date, float]] = {}
    for since in (before - timedelta(days=FRED_RECENT_DAYS), date.min):
        missing = [name for name in names if name not in found]
        if missing:
            rows = _read(conn, query, (missing, before, since))
            found.update((r.series_id, (r.date, float(r.value))) for r in rows.itertuples())
    return found


HISTORY_COLUMNS = ["ticker", "expiry", "root", "option_type", "strike", "bid", "ask"]


def history_files(conn: psycopg.Connection, schema: str, source: str, tickers: Sequence[str], day: date) -> pd.DataFrame:
    """The quotes of one (source, day) of chain_history in its Parquet files, a
    missing bid or ask as NaN."""
    found = [rows for ticker in tickers
             if (rows := option_store.files(conn, HISTORY_TABLE, source, ticker, day, day, HISTORY_COLUMNS,
                                            schema=schema)) is not None]
    if not found:
        return pd.DataFrame({c: pd.Series(dtype=float if c in ("strike", "bid", "ask") else object)
                             for c in HISTORY_COLUMNS})
    frame = pa.concat_tables(found).to_pandas()
    return frame.astype({c: object for c in ("ticker", "root", "option_type")})


def _index_history(conn: psycopg.Connection, schema: str, session: date) -> pd.DataFrame:
    """The end-of-day European index chains of `session` in chain_history."""
    columns = HISTORY_COLUMNS
    if option_store.store().reads_files:
        if not _table_exists(conn, f"{schema}.{HISTORY_LOADS_TABLE}"):
            return pd.DataFrame(columns=columns)
        return history_files(conn, schema, HISTORY_SOURCE, list(EUROPEAN_UNDERLYING), session)
    option_store.require_tables(conn, HISTORY_TABLE, HISTORY_LOADS_TABLE, schema)
    if not _table_exists(conn, f"{schema}.{HISTORY_TABLE}"):
        return pd.DataFrame(columns=columns)
    found = _read(
        conn,
        sql.SQL("SELECT {} FROM {}.{} WHERE source = %s AND ticker = ANY(%s) AND date = %s").format(
            sql.SQL(", ").join(map(sql.Identifier, columns)), sql.Identifier(schema), sql.Identifier(HISTORY_TABLE)
        ),
        (HISTORY_SOURCE, list(EUROPEAN_UNDERLYING), session),
    )
    if found.empty:
        refuse_a_hole(conn, schema, HISTORY_SOURCE, list(EUROPEAN_UNDERLYING), session)
    return found


def refuse_a_hole(conn: psycopg.Connection, schema: str, source: str, tickers: List[str], day: date) -> None:
    """A session the registry has and chain_history does not was loaded into the
    files alone: reading on would take it for a session never loaded."""
    if _table_exists(conn, f"{schema}.{HISTORY_LOADS_TABLE}") and conn.execute(
        sql.SQL("SELECT EXISTS (SELECT 1 FROM {}.{} WHERE source = %s AND ticker = ANY(%s) AND date = %s)").format(
            sql.Identifier(schema), sql.Identifier(HISTORY_LOADS_TABLE)), (source, tickers, day)).fetchone()[0]:
        raise option_store.Mismatch(f"{schema}.{HISTORY_TABLE} has not the rows of {source} {day} its registry has: "
                                    "run `ingest parquet-copy restore` (docs/option-parquet.md)")


def _table_exists(conn: psycopg.Connection, qualified: str) -> bool:
    return conn.execute("SELECT to_regclass(%s)", (qualified,)).fetchone()[0] is not None


@dataclass(frozen=True)
class Dividend:
    ex_date: date
    amount: float
    #: Projected from the history, or stored in prices.dividends (announced).
    projected: bool


def _regular_dividends(dates: List[date], amounts: List[float]) -> Tuple[List[date], List[float]]:
    """The history without its extra payments: of two ex-dates closer than
    half the usual gap, the one whose amount is further (in log) from the
    median of those around it goes. QQQ's 0.216 of 2023-12-27, nine days
    after its quarterly 0.808, is one."""
    dates, amounts = list(dates), list(amounts)
    if len(dates) < 3:
        return dates, amounts
    half_gap = float(np.median(np.diff([d.toordinal() for d in dates[-13:]]))) / 2.0
    i = 1
    while i < len(dates):
        if (dates[i] - dates[i - 1]).days < half_gap:
            usual = np.log(np.median(amounts[max(0, i - 5):i + 4]))
            off = [abs(np.log(amounts[j]) - usual) for j in (i - 1, i)]
            extra = i if off[1] >= off[0] else i - 1
            del dates[extra], amounts[extra]
        else:
            i += 1
    return dates, amounts


def _seasonal_growth(dates: List[date], amounts: List[float]) -> Optional[Tuple[int, float]]:
    """(payments a year, growth a year) when the last two years are regular
    enough to project the last one: 1, 2, 4 or 12 payments a year, two whole
    years of them at even gaps, and no change of level (a cut, a raise of
    several times): neither the year's total nor the last payment against
    its year-ago one. None otherwise."""
    if len(dates) < 2:
        return None
    gaps = np.diff([d.toordinal() for d in dates])
    usual = float(np.median(gaps[-8:]))
    per_year = min((1, 2, 4, 12), key=lambda p: abs(np.log(365.0 / p / usual)))
    cadence = 365.0 / per_year
    if abs(np.log(cadence / usual)) > np.log(1.2) or len(dates) < 2 * per_year:
        return None
    recent = gaps[-(2 * per_year - 1):]
    if recent.max() > 1.4 * cadence or recent.min() < 0.6 * cadence:
        return None
    last, before = sum(amounts[-per_year:]), sum(amounts[-2 * per_year:-per_year])
    growth = last / before
    step = amounts[-1] / amounts[-1 - per_year] / growth
    if max(growth, 1.0 / growth, step, 1.0 / step) > DIVIDEND_MAX_CHANGE:
        return None
    return per_year, growth


def dividend_schedule(history: Optional[pd.DataFrame], valuation: date, horizon: date) -> List[Dividend]:
    """The cash dividends expected in (valuation, horizon]: those already
    known, then projected ones. `history` holds what is known at the
    valuation, in today's shares.

    A regular payer (`_seasonal_growth`) repeats its last year, each payment
    52 weeks later (the weekday and the week of the quarter are kept) and
    grown by the year's total over the previous year's, compounded. Any
    other repeats its last regular amount at the median gap of its last
    DIVIDEND_HISTORY ex-dates. None when the ticker pays none, or stopped (no
    ex-date for DIVIDEND_STOPPED_AFTER gaps)."""
    if history is None or history.empty:
        return []
    ex_dates = list(pd.to_datetime(history["ex_date"]).dt.date)
    amounts = list(history["amount"].astype(float))
    known = [Dividend(d, a, False) for d, a in zip(ex_dates, amounts) if valuation < d <= horizon]
    paid = [(d, a) for d, a in zip(ex_dates, amounts) if a > 0]
    ex_dates, amounts = _regular_dividends([d for d, _ in paid], [a for _, a in paid])
    if len(ex_dates) < 2:
        return known
    recent = ex_dates[-DIVIDEND_HISTORY:]
    gap = timedelta(days=float(np.median(np.diff([d.toordinal() for d in recent]))))
    if gap.days <= 0:
        return known
    last_date = ex_dates[-1]
    if last_date < valuation and (valuation - last_date) > DIVIDEND_STOPPED_AFTER * gap:
        return known

    projected: List[Dividend] = []
    seasonal = _seasonal_growth(ex_dates, amounts)
    if seasonal is not None:
        per_year, growth = seasonal
        year = list(zip(ex_dates[-per_year:], amounts[-per_year:]))
        years = 1
        while year[0][0] + years * DIVIDEND_YEAR <= horizon:
            projected += [Dividend(d + years * DIVIDEND_YEAR, a * growth ** years, True) for d, a in year]
            years += 1
    else:
        next_date = last_date + gap
        while next_date <= horizon:
            projected.append(Dividend(next_date, amounts[-1], True))
            next_date += gap
    return known + [d for d in projected if valuation < d.ex_date <= horizon]


def project_dividends(history: Optional[pd.DataFrame], valuation: date, horizon: date) -> List[Tuple[date, float]]:
    """`dividend_schedule` as (ex_date, amount) pairs."""
    return [(d.ex_date, d.amount) for d in dividend_schedule(history, valuation, horizon)]


# -------------------------------------------------------------------- day


def _empty(columns) -> pd.DataFrame:
    return pd.DataFrame(columns=[c.name for c in columns])


def _relative_half_band(fit: parity.ParityFit) -> float:
    """The fit's half-band as a fraction of its forward: in C - P it is DF
    times as wide as in F."""
    return fit.half_band / (fit.discount * fit.forward)


def spot_gap_bp(rows: List[dict]) -> Optional[float]:
    """The median of ln(F DF / S), in basis points, over a European
    ticker's accepted expiries up to SPOT_CHECK_MATURITY: how far its quotes
    put the index from the stored close. None without a close or such an
    expiry."""
    gaps = [np.log(r["forward"] * r["discount"] / r["spot"]) for r in rows
            if r["status"] == "accepted" and r["spot"] and r["ttm"] <= SPOT_CHECK_MATURITY]
    return float(np.median(gaps)) * 1e4 if gaps else None


def _expiry_row(day, ticker, expiry, root, exercise, **values) -> dict:
    row = {c.name: None for c in EXPIRY_COLUMNS}
    row.update(date=day, ticker=ticker, expiry=expiry, root=root, exercise=exercise,
               method_version=method_version(ticker))
    row.update(values)
    return row


@dataclass
class DayInputs:
    """Everything one day's computation reads, so that `compute` needs no
    database (and tests can build it by hand)."""

    day: date
    #: The day's raw quotes: date, ticker, expiry, root, option_type,
    #: strike, bid, ask, last_trade_date.
    chain: pd.DataFrame
    #: Per quote of `chain`, aligned to its index: a stale quote.
    stale: np.ndarray
    valuation: pd.Timestamp
    #: Closes of the American tickers and of the European underlyings
    #: (^GSPC), at the valuation session.
    closes: Dict[str, float] = field(default_factory=dict)
    #: Each American ticker's stored cash dividends (ex_date, amount).
    dividends: Dict[str, pd.DataFrame] = field(default_factory=dict)
    #: Each American ticker's latest trailing yield: (date, yield).
    yields: Dict[str, Tuple[date, float]] = field(default_factory=dict)
    #: The FRED fallback's series: (date, percent).
    fred: Dict[str, Tuple[date, float]] = field(default_factory=dict)
    #: The session's end-of-day European index chains from chain_history, for
    #: the curve when the snapshot's own give none (#93). Empty until they are
    #: loaded, the next morning.
    index_history: pd.DataFrame = field(default_factory=pd.DataFrame)
    #: What a European chain of another moment than the stored close becomes:
    #: rejected (the snapshot: a late capture, #54), or kept with every quote
    #: flagged SPOT_MISMATCH (the history: the index moved between the close
    #: and the source's report, and dropping the session would drop the
    #: violent ones, #113). Its vols rest on the chain's own forward, not on
    #: the close.
    keep_spot_mismatch: bool = False

    @property
    def session(self) -> date:
        return self.valuation.tz_convert(NEW_YORK).date()


def load_inputs(conn: psycopg.Connection, day: date, schema: str = "options") -> DayInputs:
    chain = _chain(conn, schema, day)
    valuation = valuation_time(day)
    inputs = DayInputs(day=day, chain=chain, stale=np.zeros(len(chain), dtype=bool), valuation=valuation)
    if chain.empty:
        return inputs
    inputs.stale = _stale(conn, schema, inputs.session, chain)
    american_tickers = [t for t in sorted(chain["ticker"].unique()) if t not in EUROPEAN_UNDERLYING]
    underlyings = sorted({u for u, _ in EUROPEAN_UNDERLYING.values()})
    inputs.closes = _closes(conn, american_tickers + underlyings, inputs.session)
    inputs.dividends = _dividend_history(conn, american_tickers, inputs.session)
    inputs.yields = _yields(conn, american_tickers, day)
    inputs.fred = _fred(conn, inputs.session)
    inputs.index_history = _index_history(conn, schema, inputs.session)
    return inputs


def compute_day(conn: psycopg.Connection, day: date, schema: str = "options") -> Tuple[pd.DataFrame, _Day]:
    """Every kept quote of one stored day, and its expiries and registry rows."""
    return compute(load_inputs(conn, day, schema))


def dividend_source(ticker: str, inputs: DayInputs) -> str:
    """How `carry_of` carries an American ticker's dividends: discrete,
    yield or none."""
    history = inputs.dividends.get(ticker)
    if history is not None and not history.empty:
        return "discrete"
    return "yield" if ticker in inputs.yields else "none"


def _timed_schedule(ticker: str, inputs: DayInputs, horizon: date) -> List[Tuple[date, float, float]]:
    """(ex-date, years to it, amount) of `ticker`'s dividends up to `horizon`."""
    return [(d.ex_date, dividend_time(inputs.valuation, d.ex_date), d.amount)
            for d in dividend_schedule(inputs.dividends[ticker], inputs.session, horizon)]


def carry_of(ticker: str, inputs: DayInputs, spot: float, rate: float, expiry: date,
             lag: float = 0.0, schedule: Optional[List[Tuple[date, float, float]]] = None) -> Tuple[american.Carry, Optional[date]]:
    """The carry of an American underlying to one expiry, and the date of
    the dividend data it rests on.

    Discrete cash dividends whenever the ticker has a dividend history, an
    index ETF included: SPY's quarterly ex-dates move its short forwards by
    a whole dividend (1.9 $ on 2026-12-19), which a continuous yield spreads
    out. On SPY 2026-11-25/26 this took the median call/put IV gap within
    |ln K/F| < 0.02 from 0.8 to 0.3 vol points (docs/sources.md). The
    continuous trailing yield (prices.dividend_yields) is the fallback for a
    ticker without history; none, for one without either.

    `lag`: the part of `rate` that the spot does not earn, because shares are
    paid after the option's premium (`share_payment_years`): a yield, so that
    the forward grows at `rate - lag` while the price is discounted at `rate`.

    `schedule`: the ticker's `_timed_schedule` to a later expiry, if there is
    one already. Its head is the schedule to this one."""
    source = dividend_source(ticker, inputs)
    if source == "discrete":
        history = inputs.dividends[ticker]
        schedule = _timed_schedule(ticker, inputs, expiry) if schedule is None else schedule
        dividends = tuple((time, amount) for ex_date, time, amount in schedule if ex_date <= expiry)
        return american.Carry(spot=spot, rate=rate, dividend_yield=lag, dividends=dividends), history["ex_date"].iloc[-1]
    if source == "yield":
        yield_date, q = inputs.yields[ticker]
        return american.Carry(spot=spot, rate=rate, dividend_yield=q + lag), yield_date
    return american.Carry(spot=spot, rate=rate, dividend_yield=lag), None


def _time_to_settlement(valuation: pd.Timestamp, root: str, expiry: date) -> Optional[float]:
    """Years to a European expiry's settlement; None for a root whose
    settlement is not known."""
    settlement = SETTLEMENT.get(root)
    return None if settlement is None else years_between(valuation, settlement_time(expiry, settlement))


def _curve_node(free: Optional[parity.ParityFit], paid: float) -> Optional[Tuple[float, float, float, float]]:
    """What `rates.from_parity` reads of one expiry's free fit, `paid` its
    `payment_years`, or None when its quotes are too wide to say where the
    forward is."""
    if free is None or not np.isfinite(free.forward) or _relative_half_band(free) > MAX_RELATIVE_HALF_BAND:
        return None
    return paid, free.discount, free.discount_se, free.dispersion / max(free.half_band, 1e-12)


def history_curve(chain: pd.DataFrame, valuation: pd.Timestamp, session: date) -> Optional[rates.DiscountCurve]:
    """The curve the session's index chains of chain_history imply, by the same
    fits and the same node rules as the snapshot's (#93). Their quotes are of
    17:15 New York's report, not of the snapshot's minute: a discount factor is
    a slope in the strike, which the index's level does not enter."""
    nodes = []
    for group in _groups(chain):
        ttm = _time_to_settlement(valuation, group.root, group.expiry)
        if ttm is None or ttm <= 0:
            continue
        node = _curve_node(parity.fit_quotes(*group.quotes()), payment_years(session, group.expiry))
        if node is not None:
            nodes.append(node)
    return rates.from_parity(nodes, session, source="parity_history")


def compute(inputs: DayInputs) -> Tuple[pd.DataFrame, _Day]:
    """The computation of one day from its inputs (module docstring, steps 1-5)."""
    day, chain, valuation, session, closes = inputs.day, inputs.chain, inputs.valuation, inputs.session, inputs.closes
    if chain.empty:
        return pd.DataFrame(), _Day(day, pd.DataFrame(columns=[c.name for c in EXPIRY_COLUMNS]))
    chain = chain.reset_index(drop=True)
    # Rows no listed contract can have (#124): stored flagged, but no forward
    # and no discount is read from them.
    listed = ~strikes.off_grid_rows(chain)
    if not listed.all():
        logger.warning("options-chain-iv %s: strikes off the listed grid, flagged off_grid_strike: %s", day,
                       chain.loc[~listed].groupby(["ticker", "root"]).size().to_dict())

    groups = _groups(chain, np.asarray(inputs.stale, dtype=bool), listed)
    tickers = sorted({g.ticker for g in groups})
    american_tickers = [t for t in tickers if t not in EUROPEAN_UNDERLYING]

    expiry_rows: List[dict] = []
    quotes: List[_Rows] = []

    # 1. Free parity fits of the European expiries, and the day's curve. On
    # a day that is not a session (a holiday's snapshot), the index chains
    # are not the previous session's quotes (Yahoo refreshes them later, at
    # another level of the index): they are not computed, and give the curve
    # nothing (#54).
    fitted_groups = []
    nodes = []
    withheld: Dict[str, str] = {}
    for group in (g for g in groups if g.ticker in EUROPEAN_UNDERLYING):
        ticker, root, expiry = group.ticker, group.root, group.expiry
        if day != session:
            withheld[ticker] = "non_session_day"
            expiry_rows.append(_expiry_row(day, ticker, expiry, root, "european", status="rejected",
                                           rejection_reason="non_session_day", n_quotes=0))
            continue
        ttm = _time_to_settlement(valuation, root, expiry)
        if ttm is None:
            expiry_rows.append(_expiry_row(day, ticker, expiry, root, "european", status="rejected",
                                           rejection_reason="unknown_root", n_quotes=0))
            continue
        if ttm <= 0:
            continue
        free = parity.fit_quotes(*group.quotes())
        fitted_groups.append((group, ttm, free))
        node = _curve_node(free, payment_years(session, expiry))
        if node is not None:
            nodes.append(node)
    curve = rates.from_parity(nodes, session)
    if curve is None and not inputs.index_history.empty:
        curve = history_curve(inputs.index_history, valuation, session)
    if curve is None:
        curve = rates.from_fred(inputs.fred)
    if curve is None:
        logger.error("options-chain-iv %s: no discount curve (no European parity, no FRED): nothing computed", day)
        return pd.DataFrame(), _Day(day, pd.DataFrame(expiry_rows, columns=[c.name for c in EXPIRY_COLUMNS]),
                                    unusable=[t for t in tickers if t not in withheld], withheld=withheld)
    fallback = int(Flag.RATE_FALLBACK) if curve.source == "fred" else 0

    # 2. European expiries, refitted at the curve's DF.
    european_rows: Dict[str, List[Tuple[Optional[_Rows], dict]]] = {}
    for group, ttm, free in fitted_groups:
        ticker, root, expiry = group.ticker, group.root, group.expiry
        paid = payment_years(session, expiry)
        discount = float(curve.discount(paid))
        underlying, scale = EUROPEAN_UNDERLYING[ticker]
        spot = closes.get(underlying)
        spot = spot * scale if spot is not None else None
        fitted = parity.fit_quotes(*group.quotes(), discount=discount)
        base = dict(ttm=ttm, discount=discount, discount_source=curve.source, implied_rate=-np.log(discount) / ttm,
                    discount_ttm=paid, spot=spot, forward_source="parity",
                    free_discount=free.discount if free is not None else None,
                    free_discount_se=free.discount_se if free is not None else None)
        if fitted is None or not np.isfinite(fitted.forward):
            european_rows.setdefault(ticker, []).append((None, _expiry_row(
                day, ticker, expiry, root, "european", status="rejected",
                rejection_reason="too_few_pairs", n_quotes=0, **base)))
            continue
        ratio = fitted.dispersion / max(fitted.half_band, 1e-12)
        reason = None
        if ratio > MAX_PARITY_DISPERSION:
            reason = "parity_dispersion"
        elif fitted.bound_violations > MAX_BOUND_VIOLATIONS * fitted.n_pairs:
            reason = "parity_bounds"
        elif _relative_half_band(fitted) > MAX_RELATIVE_HALF_BAND:
            reason = "wide_parity_band"
        exp = _Expiry(ttm, fitted.forward, discount, "european", "parity",
                      fallback | (int(Flag.EXPIRY_REJECTED) if reason else 0), fitted.outlier_strikes)
        rows = quote_rows(group, exp)
        european_rows.setdefault(ticker, []).append((rows, _expiry_row(
            day, ticker, expiry, root, "european", forward=fitted.forward,
            implied_yield=(base["implied_rate"] - np.log(fitted.forward / spot) / ttm) if spot else None,
            parity_forward=fitted.forward, parity_dispersion=fitted.dispersion, parity_half_band=fitted.half_band,
            n_pairs=fitted.n_pairs, n_bound_violations=fitted.bound_violations, n_quotes=_length(rows),
            status="rejected" if reason else "accepted", rejection_reason=reason, **base,
        )))
    spot_gaps: Dict[str, Optional[float]] = {}
    for ticker, results in european_rows.items():
        gap = spot_gaps[ticker] = spot_gap_bp([row for _, row in results])
        mismatch = gap is not None and abs(gap) > SPOT_CHECK_BP
        if mismatch and inputs.keep_spot_mismatch:
            logger.warning("options-chain-iv %s: %s's parity forwards are %+.0f bp from the stored close "
                           "(limit %.0f): kept, flagged spot_mismatch", day, ticker, gap, SPOT_CHECK_BP)
            for rows, _ in results:
                if rows is not None:
                    rows["flags"] |= int(Flag.SPOT_MISMATCH)
        elif mismatch:
            # The chain is not of the stored close's moment: no quote is kept,
            # so the ticker is unusable that day, an error.
            logger.error("options-chain-iv %s: %s's parity forwards are %+.0f bp from the stored close "
                         "(median of ln(F DF / S) up to %d days, limit %.0f): every expiry rejected",
                         day, ticker, gap, round(SPOT_CHECK_MATURITY * 365), SPOT_CHECK_BP)
            for _, row in results:
                row.update(status="rejected", rejection_reason="spot_mismatch", n_quotes=0)
                expiry_rows.append(row)
            continue
        for rows, row in results:
            if rows is not None:
                quotes.append(rows)
            expiry_rows.append(row)

    # 3. American expiries, at the curve's DF and the carry forward, both
    # counted from payment to payment (#111). The rates are per year of T, the
    # tree's time: over T they earn what the curve does between the payments.
    dividend_dates: Dict[str, Optional[date]] = {}
    schedules = {ticker: _timed_schedule(ticker, inputs, max(g.expiry for g in groups if g.ticker == ticker))
                 for ticker in american_tickers if dividend_source(ticker, inputs) == "discrete"}
    for group in (g for g in groups if g.ticker not in EUROPEAN_UNDERLYING):
        ticker, root, expiry = group.ticker, group.root, group.expiry
        ttm = years_between(valuation, settlement_time(expiry, "pm"))
        if ttm <= 0:
            continue
        paid, carried = share_payment_years(session, expiry)
        zero = float(curve.rate(paid))
        discount = float(curve.discount(paid))
        rate, lag = -np.log(discount) / ttm, zero * (paid - carried) / ttm
        spot = closes.get(ticker)
        base = dict(ttm=ttm, discount=discount, discount_source=curve.source, implied_rate=rate, discount_ttm=paid,
                    carry_ttm=carried, spot=spot, forward_source="carry")
        if spot is None:
            expiry_rows.append(_expiry_row(day, ticker, expiry, root, "american", status="rejected",
                                           rejection_reason="no_spot", n_quotes=0, **base))
            continue
        carry, dividend_dates[ticker] = carry_of(ticker, inputs, spot, rate, expiry, lag, schedules.get(ticker))
        forward = carry.forward(ttm)

        exp = _Expiry(ttm, forward, discount, "american", "carry", fallback, np.array([]), carry)
        rows = quote_rows(group, exp, band=AMERICAN_PARITY_BAND)
        diag = _american_diagnostics(rows, forward, discount)
        at = _at_implied_spot(carry, ttm, diag["parity_forward"]) if diag["n_pairs"] >= AMERICAN_MIN_PAIRS else carry
        outliers, violations = _american_bounds(group.quotes(), at, discount, ttm)
        if rows is not None:
            rows["flags"] |= np.where(np.isin(rows["strike"], outliers), int(Flag.PARITY_OUTLIER), 0)
        reason = None
        if diag["n_pairs"] < AMERICAN_MIN_PAIRS:
            reason = "too_few_pairs"
        elif diag["parity_dispersion"] > AMERICAN_MAX_DISPERSION * max(diag["parity_half_band"], 1e-12):
            reason = "parity_dispersion"
        if rows is not None:
            stored = ((rows["flags"] & int(Flag.NOT_OTM)) == 0) | (np.abs(rows["log_moneyness"]) < BOTH_SIDES_BAND)
            rows = {name: value[stored] if isinstance(value, np.ndarray) else value for name, value in rows.items()}
            if reason:
                rows["flags"] |= int(Flag.EXPIRY_REJECTED)
            quotes.append(rows)
        expiry_rows.append(_expiry_row(
            day, ticker, expiry, root, "american", forward=forward,
            implied_yield=rate - np.log(forward / spot) / ttm, n_quotes=_length(rows), n_bound_violations=violations,
            status="rejected" if reason else "accepted", rejection_reason=reason, **diag, **base,
        ))

    frame = _frame(day, quotes)
    expiries = pd.DataFrame(expiry_rows, columns=[c.name for c in EXPIRY_COLUMNS])
    for column in EXPIRY_COLUMNS:
        if column.type == "INTEGER":
            expiries[column.name] = pd.to_numeric(expiries[column.name]).round().astype("Int64")
    kept = set(frame["ticker"].unique()) if not frame.empty else set()
    dividends = _dividend_rows(inputs, expiries, [t for t in american_tickers if t in kept])
    unusable = [t for t in tickers if t not in kept and t not in withheld]
    for ticker, reason in withheld.items():
        logger.warning("options-chain-iv %s: %s not computed (%s). Not registered.", day, ticker, reason)
    for ticker in unusable:
        raw = chain[chain["ticker"] == ticker]
        reasons = expiries.loc[expiries["ticker"] == ticker, "rejection_reason"].value_counts()
        two_sided = int(((raw["bid"] > 0) & (raw["ask"] > 0)).sum())
        logger.error(
            "options-chain-iv %s: %s keeps no quote of its %d raw ones (%d two-sided); expiries: %s. "
            "Not registered.", day, ticker, len(raw), two_sided,
            {str(k): int(v) for k, v in reasons.items()} or "none",
        )
    loads = [
        {
            "ticker": ticker, "date": day, "method_version": method_version(ticker),
            "valuation_time": valuation.to_pydatetime(),
            "curve_source": curve.source, "curve_date": curve.as_of,
            "spot_date": session if (EUROPEAN_UNDERLYING.get(ticker, (ticker,))[0] in closes) else None,
            "dividend_date": dividend_dates.get(ticker),
            "spot_gap_bp": spot_gaps.get(ticker),
            "dividend_source": None if ticker in EUROPEAN_UNDERLYING else dividend_source(ticker, inputs),
            "dividend_count": None if ticker in EUROPEAN_UNDERLYING else int((dividends["ticker"] == ticker).sum()),
        }
        for ticker in tickers if ticker in kept
    ]
    return frame, _Day(day, expiries, loads, unusable, dividends=dividends, withheld=withheld)


def _dividend_rows(inputs: DayInputs, expiries: pd.DataFrame, tickers: List[str]) -> pd.DataFrame:
    """The dividend schedule of each of `tickers` whose forwards are built
    from discrete dividends, up to its last accepted expiry: the schedule
    `carry_of` projects to any of its expiries is this one's head."""
    rows = []
    accepted = expiries[expiries["status"] == "accepted"]
    for ticker in tickers:
        if dividend_source(ticker, inputs) != "discrete":
            continue
        last = accepted.loc[accepted["ticker"] == ticker, "expiry"].max()
        if pd.isna(last):
            continue
        for d in dividend_schedule(inputs.dividends[ticker], inputs.session, last):
            rows.append({"date": inputs.day, "ticker": ticker, "ex_date": d.ex_date, "amount": d.amount,
                         "projected": d.projected, "ttm": dividend_time(inputs.valuation, d.ex_date),
                         "method_version": method_version(ticker)})
    return pd.DataFrame(rows, columns=[c.name for c in DIVIDEND_COLUMNS])


def _at_implied_spot(carry: american.Carry, ttm: float, parity_forward: float) -> american.Carry:
    """`carry` at the spot whose forward is `parity_forward`: the underlying
    at the moment of the option quotes, as they give it.

    The close is of another moment. SPY's half-band near the money is 5 to 9 bp
    of the spot and the median gap 7 to 9 bp, so at the close the bounds failed
    pairs whose two quotes agree with each other (#117). An error of the
    projected dividends or of the rate is in the gap too, and is taken out of
    the bounds with it."""
    escrowed = parity_forward * np.exp(-(carry.rate - carry.dividend_yield) * ttm)
    return replace(carry, spot=float(escrowed + carry.dividends_pv(ttm)))


def _american_bounds(quotes, carry: american.Carry, discount: float, ttm: float):
    """The strikes whose pair breaks the American parity bounds,
    S exp(-qT) - PV(D) - K <= C - P <= S - K DF, beyond its bid/ask, and
    how many there are, among `quotes` (`_Group.quotes`). S is `carry`'s spot
    (see `_at_implied_spot`)."""
    strike, bid_c, ask_c, bid_p, ask_p = parity.pair_quotes(*quotes)
    lower = carry.spot * np.exp(-carry.dividend_yield * ttm) - carry.dividends_pv(ttm) - strike
    upper = carry.spot - strike * discount
    outside = (ask_c - bid_p < lower) | (bid_c - ask_p > upper)
    return strike[outside], int(outside.sum())


def _american_diagnostics(rows: Optional[_Rows], forward: float, discount: float) -> dict:
    """European parity on the de-Americanized prices near the money: per
    strike with both sides priced, the parity forward K + (C_eu - P_eu) / DF.
    Their median's gap from the carry forward measures the spot's asynchrony
    and any error in r or q; their dispersion, against their spreads, the
    expiry's consistency."""
    out = {"parity_forward": None, "carry_forward_gap": None, "parity_dispersion": None,
           "parity_half_band": None, "n_pairs": 0}
    if rows is None:
        return out
    price, bid, ask = rows["price_european"], rows["bid"], rows["ask"]
    calls, puts = parity.match_sides(rows["option_type"] == "call", rows["strike"],
                                     np.isfinite(price) & (bid > 0) & (ask > 0))
    strike = rows["strike"][calls]
    out["n_pairs"] = len(strike)
    if not len(strike):
        return out
    implied = strike + (price[calls] - price[puts]) / discount
    half = ((ask[calls] - bid[calls]) + (ask[puts] - bid[puts])) / 2.0 / discount
    center = float(np.median(implied))
    out["parity_forward"] = center
    out["carry_forward_gap"] = center - forward
    out["parity_dispersion"] = float(1.4826 * np.median(np.abs(implied - center)))
    out["parity_half_band"] = float(np.median(half))
    return out
