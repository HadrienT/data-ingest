"""Time-series momentum, rebuilt from Moskowitz, Ooi and Pedersen (2012) on
the futures, indices, currencies and yields this repository holds.

A replication of the factor, not AQR's series: AQR's terms forbid storing
the one it publishes (#69). Computed from `prices.sp500_daily` (indices and
continuous commodity futures), `fx.ecb_reference_rates` (currencies) and
`macro.fred_series` (Treasury yields and the 3-month bill) into
`factors.tsmom`.

**Method** (Moskowitz, Ooi and Pedersen 2012, "Time series momentum", JFE
104, sections 2.4 and 4). For each instrument, from its daily excess
returns:

- the ex-ante volatility is the exponentially weighted standard deviation
  of daily returns with a centre of mass of 60 days, annualised with 261
  days;
- at the end of each month `t` the position for the next month is the sign
  of the instrument's excess return over the 12 months to `t`, scaled to a
  40 % annualised volatility: `sign(r_12m) * 0.40 / sigma_t`;
- the factor is the equal-weighted average over the instruments that have a
  position, by asset class and over all of them (`all`, the paper's
  diversified TSMOM).

Only data up to `t` forms the position held after `t`.

**The universe** (`INSTRUMENTS`), 24 instruments where the paper has 58
futures:

| asset class | instruments | what the excess return is |
|---|---|---|
| `equity` | S&P 500, Nasdaq Composite, FTSE 100, DAX, CAC 40, Nikkei 225 (indices) | the index's price return in its currency |
| `commodity` | WTI, Brent, gold, silver, copper (Yahoo's continuous front month) | the series' return |
| `currency` | AUD, CAD, CHF, EUR, GBP, JPY, NOK, NZD, SEK against the USD (ECB reference rates) | the spot return of the currency against the USD |
| `bond` | US Treasuries 2, 5, 10 and 30 years (FRED constant-maturity par yields) | a par bond's return at the yield, less the bill |

**Rows.** One per `portfolio`: an instrument (`sp500`, `gold`, `eur`,
`ust-10y`...), an asset class (`equity`, `commodity`, `currency`, `bond`)
or `all`. `frequency` `monthly`: the month's return, dated on the month's
last calendar day, for the months that are over; `daily`: each day's,
including the month in progress, with the month's positions held constant,
so they do not compound exactly to the monthly ones. Returns are **decimal**
(0.01 is 1 %). An instrument row has its `signal` (+1 or -1), ex-ante
`volatility`, `position` (the leverage, signed) and `excess_return` (the
instrument's own, unlevered); `tsmom_return` is the strategy's. An
aggregate row has `instruments`, the number averaged, and no signal.

**What can be wrong** (docs/replicated-factors.md has the deviations in
full):

- **Not futures, mostly.** Equity indices are price indices: their return
  leaves out the dividend yield less the interest rate a future's return
  carries (and the DAX is a total-return index). Currencies are spot rates,
  without the interest differential a forward earns. Bonds are a constant-
  maturity par bond repriced at each day's yield, not a future (no roll
  down, no cheapest-to-deliver).
- **The commodity series roll.** Yahoo's `CL=F` and the like splice the
  front contracts without adjustment: the price gap at each roll is counted
  as a return. In contango that flatters a long position.
- **A thin universe.** 24 instruments, a third of them currencies, and
  one country's bonds; the paper's diversification is not there, and its
  aggregate's volatility is higher.
- A gap of more than `MAX_GAP_DAYS` without a price breaks the series: the
  instrument has no return for that month and needs 12 new months before it
  has a position again (the 30-year yield was not published from 2002 to
  2006).

Recomputed whole after each run of its inputs, in under a minute.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, Iterator, List, Tuple

import numpy as np
import pandas as pd

from . import _replication as rep
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.tsmom_factor")

#: The volatility a position is scaled to, annualised.
TARGET_VOL = 0.40
#: Centre of mass of the EWMA variance, in days, and the annualisation.
VOL_COM_DAYS = 60
VOL_ANNUAL_DAYS = 261
#: The least number of daily returns a volatility is computed from.
VOL_MIN_DAYS = 120
#: The look-back of the signal, in months.
LOOKBACK_MONTHS = 12
#: A longer gap between two prices is a break in the series, not a return.
MAX_GAP_DAYS = 10


@dataclass(frozen=True)
class Instrument:
    id: str
    asset_class: str
    kind: str  # "price" | "fx" | "yield"
    series: str  # the ticker, currency or FRED series it is read from
    maturity: float = 0.0  # years, for a yield


INSTRUMENTS: Tuple[Instrument, ...] = (
    Instrument("sp500", "equity", "price", "^GSPC"),
    Instrument("nasdaq-composite", "equity", "price", "^IXIC"),
    Instrument("ftse-100", "equity", "price", "^FTSE"),
    Instrument("dax", "equity", "price", "^GDAXI"),
    Instrument("cac-40", "equity", "price", "^FCHI"),
    Instrument("nikkei-225", "equity", "price", "^N225"),
    Instrument("wti-crude", "commodity", "price", "CL=F"),
    Instrument("brent-crude", "commodity", "price", "BZ=F"),
    Instrument("gold", "commodity", "price", "GC=F"),
    Instrument("silver", "commodity", "price", "SI=F"),
    Instrument("copper", "commodity", "price", "HG=F"),
    *(Instrument(c.lower(), "currency", "fx", c)
      for c in ("AUD", "CAD", "CHF", "EUR", "GBP", "JPY", "NOK", "NZD", "SEK")),
    Instrument("ust-2y", "bond", "yield", "DGS2", 2.0),
    Instrument("ust-5y", "bond", "yield", "DGS5", 5.0),
    Instrument("ust-10y", "bond", "yield", "DGS10", 10.0),
    Instrument("ust-30y", "bond", "yield", "DGS30", 30.0),
)
ASSET_CLASSES = ("equity", "commodity", "currency", "bond")


def _series_returns(values: pd.Series) -> pd.Series:
    """Returns between consecutive observations, NaN across a gap."""
    values = values.dropna().sort_index()
    gap = values.index.to_series().diff().dt.days
    out = values / values.shift(1) - 1.0
    return out.where(gap <= MAX_GAP_DAYS)


def par_bond_price(coupon: pd.Series, yld: pd.Series, years: float) -> pd.Series:
    """Price (per 1 of face) of a bond paying `coupon` semi-annually for
    `years`, at the yield `yld`; both decimal."""
    n = 2 * years
    yld = yld.mask(yld.abs() < 1e-9, 1e-9)  # the annuity's limit at a zero yield
    discount = (1.0 + yld / 2.0) ** (-n)
    return coupon / 2.0 * (1.0 - discount) / (yld / 2.0) + discount


def bond_returns(yields_pct: pd.Series, years: float, rf: pd.Series) -> pd.Series:
    """Daily excess returns of a constant-maturity par bond: bought at par
    at yesterday's yield, its coupon accrued, repriced at today's yield,
    less the bill. NaN across a gap."""
    y = (yields_pct.dropna().sort_index() / 100.0)
    previous = y.shift(1)
    gap = y.index.to_series().diff().dt.days
    total = par_bond_price(previous, y, years) - 1.0 + previous * gap / 365.0
    excess = total - rf.reindex(y.index)
    return excess.where(gap <= MAX_GAP_DAYS)


def instrument_returns(prices: pd.DataFrame, fx: pd.DataFrame, fred: pd.DataFrame) -> Dict[str, pd.Series]:
    """{instrument id: its daily excess returns on its own days}.

    `prices`: date x ticker closes; `fx`: date x currency, units per EUR
    (USD among them); `fred`: date x series, percent. An instrument whose
    series is absent is left out.
    """
    out: Dict[str, pd.Series] = {}
    has_rf = rep.RF_SERIES in fred.columns
    for inst in INSTRUMENTS:
        if inst.kind == "price" and inst.series in prices.columns:
            out[inst.id] = _series_returns(prices[inst.series])
        elif inst.kind == "fx" and "USD" in fx.columns and (inst.series == "EUR" or inst.series in fx.columns):
            # The ECB quotes units per euro: the euro itself is the USD rate.
            usd_per_unit = fx["USD"] if inst.series == "EUR" else fx["USD"] / fx[inst.series]
            out[inst.id] = _series_returns(usd_per_unit)
        elif inst.kind == "yield" and inst.series in fred.columns and has_rf:
            days = fred[inst.series].dropna().index
            rf_inst = rep.daily_rf(fred[rep.RF_SERIES], days)
            out[inst.id] = bond_returns(fred[inst.series], inst.maturity, rf_inst)
    return {k: v for k, v in out.items() if v.notna().any()}


def monthly_returns(daily: pd.Series) -> pd.Series:
    """Month (Period) -> compounded return, NaN for a month with a gap."""
    return daily.groupby(daily.index.to_period("M")).apply(rep.compound)


def ex_ante_vol(daily: pd.Series) -> pd.Series:
    """Annualised EWMA volatility known at each day's close."""
    r = daily.dropna()
    var = r.ewm(com=VOL_COM_DAYS, min_periods=VOL_MIN_DAYS).var(bias=True)
    return np.sqrt(VOL_ANNUAL_DAYS * var)


def positions(daily: pd.Series) -> pd.DataFrame:
    """Month (Period) of formation -> signal, volatility, position, for the
    month after it."""
    months = monthly_returns(daily)
    if months.empty:
        return pd.DataFrame(columns=["signal", "volatility", "position"])
    full = months.reindex(pd.period_range(months.index.min(), months.index.max(), freq="M"))
    past = (1.0 + full).rolling(LOOKBACK_MONTHS, min_periods=LOOKBACK_MONTHS).apply(np.prod, raw=True) - 1.0
    vol = ex_ante_vol(daily)
    vol_at_end = vol.groupby(vol.index.to_period("M")).last().reindex(full.index)
    frame = pd.DataFrame({"signal": np.sign(past), "volatility": vol_at_end})
    frame["position"] = frame["signal"] * TARGET_VOL / frame["volatility"]
    return frame.dropna()


def compute_tsmom(returns: Dict[str, pd.Series], today) -> pd.DataFrame:
    """Every row of the table, without `computed_at`.

    `returns`: {instrument id: daily excess returns}; `today`: the run's
    date, which says which months are over.
    """
    today = pd.Timestamp(today).date()
    classes = {i.id: i.asset_class for i in INSTRUMENTS}
    rows: List[dict] = []
    monthly_parts, daily_parts = [], []
    for inst, daily in returns.items():
        daily = daily.sort_index()
        pos = positions(daily)
        if pos.empty:
            continue
        months = monthly_returns(daily)
        for formed, p in pos.iterrows():
            held = formed + 1
            last_day = held.to_timestamp(how="end").date()
            days = daily[(daily.index.to_period("M") == held)].dropna()
            common = {"portfolio": inst, "asset_class": classes[inst], "instruments": 1,
                      "formed_on": formed.to_timestamp(how="end").date(), "signal": float(p.signal),
                      "volatility": float(p.volatility), "position": float(p.position)}
            for day, r in days.items():
                rows.append({"frequency": "daily", "date": day.date(), "excess_return": r,
                             "tsmom_return": p.position * r, **common})
                daily_parts.append((day, held, inst, p.position * r))
            if rep.complete(last_day, today) and held in months.index and not pd.isna(months[held]):
                r = float(months[held])
                rows.append({"frequency": "monthly", "date": last_day, "excess_return": r,
                             "tsmom_return": p.position * r, **common})
                monthly_parts.append((held, inst, p.position * r))
            daily_parts.append((None, held, inst, 0.0))  # counts the instrument in its month
    rows.extend(_aggregates(monthly_parts, daily_parts, classes))
    return pd.DataFrame(rows)


def _aggregates(monthly_parts, daily_parts, classes) -> List[dict]:
    """The equal-weighted portfolios. A month's average is over the
    instruments with a position and a return that month; a day's is the sum
    of the day's returns over the number of instruments with a position in
    its month, so an instrument whose market is closed that day counts as
    flat rather than leaving the average."""
    rows: List[dict] = []
    groups = {"all": None, **{c: c for c in ASSET_CLASSES}}
    monthly = pd.DataFrame(monthly_parts, columns=["month", "inst", "ret"])
    daily = pd.DataFrame(daily_parts, columns=["day", "month", "inst", "ret"])
    for name, cls in groups.items():
        m = monthly if cls is None else monthly[monthly["inst"].map(classes) == cls]
        for month, part in m.groupby("month"):
            rows.append({"frequency": "monthly", "date": month.to_timestamp(how="end").date(), "portfolio": name,
                         "asset_class": name, "instruments": len(part), "formed_on": (month - 1).to_timestamp(how="end").date(),
                         "tsmom_return": float(part["ret"].mean())})
        d = daily if cls is None else daily[daily["inst"].map(classes) == cls]
        if d.empty:
            continue
        held = d.groupby("month")["inst"].nunique()
        days = d.dropna(subset=["day"])
        for (day, month), part in days.groupby(["day", "month"]):
            rows.append({"frequency": "daily", "date": day.date(), "portfolio": name, "asset_class": name,
                         "instruments": int(held[month]), "formed_on": (month - 1).to_timestamp(how="end").date(),
                         "tsmom_return": float(part["ret"].sum() / held[month])})
    return rows


class TsmomFactor(Source):
    name = "tsmom-factor"
    description = ("Time-series momentum rebuilt from Moskowitz-Ooi-Pedersen (2012) on 24 indices, commodity "
                   "futures, currencies and Treasury yields, monthly and daily, decimal (a replication, not AQR's series)")
    write_mode = WriteMode.UPSERT
    inputs = ("sp500-prices", "ecb-fx", "fred-macro")
    lookback_days = 0
    #: The tables it reads, test schemas in the tests.
    prices_table = "prices.sp500_daily"
    fx_table = "fx.ecb_reference_rates"
    fred_table = rep.FRED_LATEST

    table = TableSpec(
        schema="factors",
        name="tsmom",
        columns=(
            Column("frequency", "TEXT", nullable=False),
            Column("portfolio", "TEXT", nullable=False),
            Column("date", "DATE", nullable=False),
            Column("asset_class", "TEXT", nullable=False),
            Column("instruments", "INTEGER", nullable=False),
            Column("formed_on", "DATE", nullable=False),
            Column("signal", "DOUBLE PRECISION"),
            Column("volatility", "DOUBLE PRECISION"),
            Column("position", "DOUBLE PRECISION"),
            Column("excess_return", "DOUBLE PRECISION"),
            Column("tsmom_return", "DOUBLE PRECISION", nullable=False),
            Column("computed_at", "TIMESTAMPTZ", nullable=False),
        ),
        primary_key=("frequency", "portfolio", "date"),
        indexes=(("date",),),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        raise NotImplementedError("tsmom-factor reads the database: see frames")

    def frames(self, db, window: Window) -> Iterator[pd.DataFrame]:
        tickers = [i.series for i in INSTRUMENTS if i.kind == "price"]
        currencies = ["USD"] + [i.series for i in INSTRUMENTS if i.kind == "fx" and i.series != "EUR"]
        series = [rep.RF_SERIES] + [i.series for i in INSTRUMENTS if i.kind == "yield"]
        with db.connect() as conn:
            missing = rep.missing_tables(conn, (self.prices_table, self.fx_table, self.fred_table))
            if missing:
                logger.warning("%s: %s does not exist yet", self.name, missing)
                return
            prices = pd.DataFrame(conn.execute(
                f"SELECT date, ticker, close FROM {self.prices_table} WHERE ticker = ANY(%s) AND close > 0",
                (tickers,)).fetchall(), columns=["date", "ticker", "close"])
            fx = pd.DataFrame(conn.execute(
                f"SELECT date, currency, value FROM {self.fx_table} WHERE currency = ANY(%s) AND value > 0",
                (currencies,)).fetchall(), columns=["date", "currency", "value"])
            fred = rep.read_fred(conn, series, self.fred_table)
        returns = instrument_returns(_wide(prices, "ticker", "close"), _wide(fx, "currency", "value"), fred)
        if not returns:
            logger.warning("%s: no instrument to compute from", self.name)
            return
        frame = compute_tsmom(returns, datetime.now(timezone.utc).date())
        if frame.empty:
            logger.warning("%s: not enough history for a signal", self.name)
            return
        frame["instruments"] = frame["instruments"].astype(int)
        frame["computed_at"] = datetime.now(timezone.utc)
        logger.info("%s: %d instruments, %d rows, %s to %s", self.name, len(returns), len(frame),
                    frame["date"].min(), frame["date"].max())
        yield frame[self.table.column_names]


def _wide(frame: pd.DataFrame, column: str, value: str) -> pd.DataFrame:
    if frame.empty:
        return pd.DataFrame()
    frame = frame.assign(date=pd.to_datetime(frame["date"]))
    return frame.pivot(index="date", columns=column, values=value).sort_index()
