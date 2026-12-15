"""Betting Against Beta, rebuilt from Frazzini and Pedersen (2014) on the S&P 500.

A replication of the factor, not AQR's series: AQR's terms forbid storing
the one it publishes (#69). Computed from `prices.raw_daily`,
`prices.dividends`, `prices.splits` (total returns), `prices.sp500_membership`
(the universe) and the 3-month bill of `macro.fred_series` (the risk-free
rate) into `factors.bab`.

**Method** (Frazzini and Pedersen 2014, "Betting against beta", JFE 111,
section 3.1). At the last trading day `t` of each month:

- the universe is the S&P 500 members on `t` (point in time) that have a
  beta and a quote on `t`;
- a stock's beta is `rho * sigma_i / sigma_m`, with the volatilities the
  standard deviations of one-day log returns over one year (252 days, at
  least 120) and the correlation that of overlapping three-day log returns
  over five years (1260 days, at least 750); it is shrunk towards one,
  `0.6 beta + 0.4`. The market is SPY with its dividends;
- the stocks are ranked by beta; the high-beta leg weighs each stock above
  the median rank by its distance to it, the low-beta leg each stock below,
  each leg summing to one;
- held to the next month end, both legs are levered to a beta of one:
  `BAB = (r_L - rf) / beta_L - (r_H - rf) / beta_H`, with `beta_L` and
  `beta_H` the legs' weighted betas at `t`.

Only data up to `t` forms the portfolio held after `t`.

**Rows.** `frequency` `monthly`: the month's return, dated on the month's
last calendar day, for the months that are over. `daily`: each trading
day's, including the month in progress; the legs are held buy-and-hold over
the month (the weights drift with the prices), so the daily leg returns
compound to the monthly ones, but the factor's daily returns apply the
constant leverage of `t` to them and do not compound exactly to the monthly
factor. Returns are **decimal** (0.01 is 1 %), unlike the percent of
`factors.french_daily`. `low_excess` and `high_excess` are the legs' returns
over the bill, before leverage; `beta_low` and `beta_high` their ex-ante
betas; `stocks` the size of the universe at `t`; `formed_on` is `t`.

**What can be wrong** (docs/replicated-factors.md has the deviations from
the paper in full):

- **Survivorship.** `prices.raw_daily` has today's members and those that
  left in the last two years; the companies that left earlier are not
  priced (`_equity_raw_common`). About 40 % of the members of 2000 are in
  the universe, 55 % of those of 2010, more than 95 % from 2025: the early
  years are a BAB of the survivors.
- **The S&P 500, not CRSP.** Large caps only, and SPY as the market, where
  the paper sorts every CRSP common stock against the CRSP value-weighted
  index.
- A stock that stops trading in a holding month earns nothing for the rest
  of it (its later returns count as zero), where CRSP would have its
  delisting return.
- The eleven corporate events Yahoo gets wrong (`_equity_raw_common`) are
  in the stock returns as Yahoo gives them.
- The first month is formed once five years of three-day returns can give
  three years of them (750 days), early 2003.

Recomputed whole after each run of its inputs, in under a minute.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Iterator, Tuple

import numpy as np
import pandas as pd

from . import _replication as rep
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.bab_factor")

#: The market portfolio: SPY with its dividends, as `equity-raw-prices` says
#: a backtest should use for the S&P 500's total return.
MARKET = "SPY"
#: One year of daily returns for the volatilities, and the least accepted.
VOL_DAYS, VOL_MIN_DAYS = 252, 120
#: Five years of three-day returns for the correlations, and the least.
CORR_DAYS, CORR_MIN_DAYS = 1260, 750
#: Overlapping returns over this many days for the correlations.
CORR_HORIZON = 3
#: Shrinkage of the time-series beta towards the cross-sectional prior.
SHRINK_WEIGHT, PRIOR_BETA = 0.6, 1.0


def total_returns(closes: pd.DataFrame, dividends: pd.DataFrame, splits: pd.DataFrame) -> pd.DataFrame:
    """date x ticker total returns from quoted prices and their events:
    `s (P_t + D_t) / P_prev - 1` (`_equity_raw_common`), with `P_prev` the
    ticker's previous quote. NaN where there is no quote.

    `closes`: date, ticker, close; `dividends`: ticker, ex_date, amount;
    `splits`: ticker, date, ratio.
    """
    frame = closes.dropna(subset=["close"]).copy()
    frame["date"] = pd.to_datetime(frame["date"])
    frame = frame.sort_values(["ticker", "date"])
    div = dividends.rename(columns={"ex_date": "date"}).assign(date=lambda d: pd.to_datetime(d["date"]))
    spl = splits.assign(date=lambda d: pd.to_datetime(d["date"]))
    frame = frame.merge(div[["ticker", "date", "amount"]], on=["ticker", "date"], how="left")
    frame = frame.merge(spl[["ticker", "date", "ratio"]], on=["ticker", "date"], how="left")
    previous = frame.groupby("ticker")["close"].shift(1)
    s = pd.to_numeric(frame["ratio"]).fillna(1.0)
    amount = pd.to_numeric(frame["amount"]).fillna(0.0)
    frame["ret"] = s * (frame["close"] + amount) / previous - 1.0
    return frame.pivot(index="date", columns="ticker", values="ret").sort_index().astype(float)


def shrunk_betas(stocks: pd.DataFrame, market: pd.Series) -> pd.DataFrame:
    """date x ticker betas, as known at each day's close."""
    log_s, log_m = np.log1p(stocks), np.log1p(market)
    vol_s = log_s.rolling(VOL_DAYS, min_periods=VOL_MIN_DAYS).std()
    vol_m = log_m.rolling(VOL_DAYS, min_periods=VOL_MIN_DAYS).std()
    long_s = log_s.rolling(CORR_HORIZON).sum()
    long_m = log_m.rolling(CORR_HORIZON).sum()
    corr = long_s.rolling(CORR_DAYS, min_periods=CORR_MIN_DAYS).corr(long_m)
    beta = corr.mul(vol_s).div(vol_m, axis=0)
    return SHRINK_WEIGHT * beta + (1.0 - SHRINK_WEIGHT) * PRIOR_BETA


def rank_weights(betas: pd.Series) -> Tuple[pd.Series, pd.Series]:
    """(low-beta weights, high-beta weights), each summing to one."""
    z = betas.rank()
    centred = z - z.mean()
    k = 2.0 / centred.abs().sum()
    return k * (-centred).clip(lower=0.0), k * centred.clip(lower=0.0)


def members_on(membership: pd.DataFrame, day) -> set:
    """Tickers in the index on `day`: added on or before it, not removed by it."""
    day = pd.Timestamp(day).date()
    added = membership["date_added"] <= day
    removed = membership["date_removed"].map(lambda d: d is not None and not pd.isna(d) and d <= day)
    return set(membership.loc[added & ~removed, "ticker"])


def _leg(holding: pd.DataFrame, weights: pd.Series) -> pd.Series:
    """Daily returns of a buy-and-hold portfolio over `holding`, a missing
    return counting as zero (the position stays as it was)."""
    growth = (1.0 + holding[weights.index].fillna(0.0)).cumprod()
    value = growth.to_numpy() @ weights.to_numpy()
    value = pd.Series(value, index=holding.index)
    return value / value.shift(1, fill_value=1.0) - 1.0


def compute_bab(returns: pd.DataFrame, membership: pd.DataFrame, rf_discount: pd.Series,
                today) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """(monthly rows, daily rows) of the factor, without `computed_at`.

    `returns`: date x ticker total returns, the market's column included;
    `membership`: ticker, date_added, date_removed; `rf_discount`: the
    bill's discount rate in percent by date; `today`: the run's date, which
    says which months are over.
    """
    today = pd.Timestamp(today).date()
    if MARKET not in returns.columns:
        raise ValueError(f"no returns for the market, {MARKET}")
    market = returns[MARKET].dropna()
    stocks = returns.drop(columns=[MARKET]).reindex(market.index)
    betas = shrunk_betas(stocks, market)
    rf = rep.daily_rf(rf_discount, market.index)
    ends = rep.last_days_of_months(market.index)

    monthly, daily = [], []
    for i, formed in enumerate(ends):
        row = betas.loc[formed]
        quoted = stocks.loc[formed].notna()
        eligible = sorted(members_on(membership, formed) & set(row.index[row.notna() & quoted]))
        if len(eligible) < 2:
            continue
        beta = row[eligible]
        w_low, w_high = rank_weights(beta)
        beta_low, beta_high = float(w_low @ beta), float(w_high @ beta)
        stop = ends[i + 1] if i + 1 < len(ends) else market.index[-1]
        days = market.index[(market.index > formed) & (market.index <= stop)]
        if days.empty:
            continue
        holding = stocks.loc[days]
        low, high = _leg(holding, w_low), _leg(holding, w_high)
        rf_days = rf.loc[days]
        bab = (low - rf_days) / beta_low - (high - rf_days) / beta_high
        common = {"formed_on": formed.date(), "beta_low": beta_low, "beta_high": beta_high, "stocks": len(eligible)}
        for day in days:
            daily.append({"frequency": "daily", "date": day.date(), "bab": bab[day],
                          "low_excess": low[day] - rf_days[day], "high_excess": high[day] - rf_days[day], **common})
        last = rep.month_end(days[-1])
        if i + 1 < len(ends) and rep.complete(last, today):
            r_low, r_high, r_f = rep.compound(low), rep.compound(high), rep.compound(rf_days)
            monthly.append({"frequency": "monthly", "date": last,
                            "bab": (r_low - r_f) / beta_low - (r_high - r_f) / beta_high,
                            "low_excess": r_low - r_f, "high_excess": r_high - r_f, **common})
    return pd.DataFrame(monthly), pd.DataFrame(daily)


class BabFactor(Source):
    name = "bab-factor"
    description = ("Betting Against Beta rebuilt from Frazzini-Pedersen (2014) on the S&P 500, "
                   "monthly and daily, decimal returns (a replication, not AQR's series)")
    write_mode = WriteMode.UPSERT
    inputs = ("equity-raw-prices", "equity-dividends", "equity-splits", "sp500-membership", "fred-macro")
    lookback_days = 0
    #: The tables it reads, test schemas in the tests.
    prices_table = "prices.raw_daily"
    dividends_table = "prices.dividends"
    splits_table = "prices.splits"
    membership_table = "prices.sp500_membership"
    fred_table = rep.FRED_LATEST

    table = TableSpec(
        schema="factors",
        name="bab",
        columns=(
            Column("frequency", "TEXT", nullable=False),
            Column("date", "DATE", nullable=False),
            Column("bab", "DOUBLE PRECISION", nullable=False),
            Column("low_excess", "DOUBLE PRECISION", nullable=False),
            Column("high_excess", "DOUBLE PRECISION", nullable=False),
            Column("beta_low", "DOUBLE PRECISION", nullable=False),
            Column("beta_high", "DOUBLE PRECISION", nullable=False),
            Column("stocks", "INTEGER", nullable=False),
            Column("formed_on", "DATE", nullable=False),
            Column("computed_at", "TIMESTAMPTZ", nullable=False),
        ),
        primary_key=("frequency", "date"),
        indexes=(("date",),),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        raise NotImplementedError("bab-factor reads the database: see frames")

    def frames(self, db, window: Window) -> Iterator[pd.DataFrame]:
        tables = (self.prices_table, self.dividends_table, self.splits_table, self.membership_table, self.fred_table)
        with db.connect() as conn:
            missing = rep.missing_tables(conn, tables)
            if missing:
                logger.warning("%s: %s does not exist yet", self.name, missing)
                return
            closes = pd.DataFrame(conn.execute(
                f"SELECT date, ticker, close FROM {self.prices_table} WHERE close > 0"
            ).fetchall(), columns=["date", "ticker", "close"])
            dividends = pd.DataFrame(conn.execute(
                f"SELECT ticker, ex_date, amount FROM {self.dividends_table}"
            ).fetchall(), columns=["ticker", "ex_date", "amount"])
            splits = pd.DataFrame(conn.execute(
                f"SELECT ticker, date, ratio FROM {self.splits_table}"
            ).fetchall(), columns=["ticker", "date", "ratio"])
            membership = pd.DataFrame(conn.execute(
                f"SELECT ticker, date_added, date_removed FROM {self.membership_table} "
                f"WHERE as_of = (SELECT MAX(as_of) FROM {self.membership_table})"
            ).fetchall(), columns=["ticker", "date_added", "date_removed"])
            fred = rep.read_fred(conn, [rep.RF_SERIES], self.fred_table)
        if closes.empty or membership.empty or rep.RF_SERIES not in fred.columns:
            logger.warning("%s: nothing to compute from", self.name)
            return
        returns = total_returns(closes, dividends, splits)
        today = datetime.now(timezone.utc).date()
        monthly, daily = compute_bab(returns, membership, fred[rep.RF_SERIES], today)
        frame = pd.concat([monthly, daily], ignore_index=True).dropna(subset=["bab"])
        if frame.empty:
            logger.warning("%s: not enough history for a beta", self.name)
            return
        frame["stocks"] = frame["stocks"].astype(int)
        frame["computed_at"] = datetime.now(timezone.utc)
        logger.info("%s: %d months, %d days, %s to %s", self.name, len(monthly), len(daily),
                    frame["date"].min(), frame["date"].max())
        yield frame[self.table.column_names]
