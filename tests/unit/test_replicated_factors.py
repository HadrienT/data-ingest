"""bab-factor and tsmom-factor on synthetic prices: the method of each paper,
and no look-ahead."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from data_ingest.sources import _replication as rep
from data_ingest.sources import bab_factor as bab
from data_ingest.sources import tsmom_factor as ts


# ─────────────────────────────────────────────────────────── shared ──────

def test_bill_yield_is_the_bond_equivalent_of_the_discount():
    out = rep.bill_yield(pd.Series([4.0]))
    assert out.iloc[0] == pytest.approx(365 * 0.04 / (360 - 91 * 0.04))


def test_daily_rf_earns_the_rate_known_at_the_start_of_the_period():
    rates = pd.Series([4.0, 8.0], index=pd.to_datetime(["2024-01-02", "2024-01-05"]))
    days = pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-05", "2024-01-08"])
    rf = rep.daily_rf(rates, days)
    y4, y8 = rep.bill_yield(pd.Series([4.0, 8.0]))
    assert rf.iloc[0] == 0.0
    assert rf.iloc[1] == pytest.approx(y4 * 1 / 365)
    # The rate published on the 5th is not earned before the 5th's close.
    assert rf.iloc[2] == pytest.approx(y4 * 2 / 365)
    assert rf.iloc[3] == pytest.approx(y8 * 3 / 365)


def test_compound_and_month_ends():
    assert rep.compound(pd.Series([0.1, -0.1])) == pytest.approx(-0.01)
    assert np.isnan(rep.compound(pd.Series([0.1, np.nan])))
    assert np.isnan(rep.compound(pd.Series([], dtype=float)))
    days = pd.to_datetime(["2024-01-30", "2024-01-31", "2024-02-01", "2024-02-28"])
    assert list(rep.last_days_of_months(days)) == list(pd.to_datetime(["2024-01-31", "2024-02-28"]))
    assert rep.month_end("2024-02-10") == date(2024, 2, 29)
    assert rep.complete(date(2024, 2, 29), date(2024, 3, 1))
    assert not rep.complete(date(2024, 2, 29), date(2024, 2, 29))


# ──────────────────────────────────────────────────────────────── BAB ──────

def test_total_returns_credit_dividends_and_splits():
    closes = pd.DataFrame({
        "date": pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"]),
        "ticker": "AAA", "close": [100.0, 99.0, 50.0],
    })
    dividends = pd.DataFrame({"ticker": ["AAA"], "ex_date": [date(2024, 1, 3)], "amount": [2.0]})
    splits = pd.DataFrame({"ticker": ["AAA"], "date": [date(2024, 1, 4)], "ratio": [2.0]})
    out = bab.total_returns(closes, dividends, splits)["AAA"]
    assert np.isnan(out.iloc[0])
    assert out.iloc[1] == pytest.approx(101 / 100 - 1)
    assert out.iloc[2] == pytest.approx(2 * 50 / 99 - 1)


def test_rank_weights_sum_to_one_per_leg_and_lean_on_the_extremes():
    betas = pd.Series([0.5, 0.8, 1.0, 1.2, 1.6], index=list("abcde"))
    low, high = bab.rank_weights(betas)
    assert low.sum() == pytest.approx(1.0) and high.sum() == pytest.approx(1.0)
    assert low["a"] > low["b"] > 0 and low[["c", "d", "e"]].sum() == 0
    assert high["e"] > high["d"] > 0 and high[["a", "b", "c"]].sum() == 0


def test_members_on_is_point_in_time():
    membership = pd.DataFrame({
        "ticker": ["A", "B", "C"],
        "date_added": [date(2000, 1, 1), date(2010, 1, 1), date(2000, 1, 1)],
        "date_removed": [None, None, date(2005, 1, 1)],
    })
    assert bab.members_on(membership, date(2004, 12, 31)) == {"A", "C"}
    assert bab.members_on(membership, date(2005, 1, 1)) == {"A"}
    assert bab.members_on(membership, date(2010, 1, 1)) == {"A", "B"}


def _market_world(years=5, seed=0, betas=(0.4, 0.7, 1.0, 1.3, 1.6, 1.9)):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2015-01-01", periods=252 * years)
    market = rng.normal(0.0004, 0.01, len(days))
    returns = {"SPY": market}
    for i, b in enumerate(betas):
        returns[f"S{i}"] = b * market + rng.normal(0, 0.01, len(days))
    frame = pd.DataFrame(returns, index=days)
    frame.iloc[0] = np.nan
    membership = pd.DataFrame({"ticker": [f"S{i}" for i in range(len(betas))],
                               "date_added": date(2000, 1, 1), "date_removed": None})
    rf = pd.Series(2.0, index=days)
    return frame, membership, rf


def test_bab_betas_are_estimated_shrunk_and_levered_to_one():
    returns, membership, rf = _market_world()
    betas = bab.shrunk_betas(returns.drop(columns="SPY"), returns["SPY"]).iloc[-1]
    true = np.array([0.4, 0.7, 1.0, 1.3, 1.6, 1.9])
    assert betas.to_numpy() == pytest.approx(0.6 * true + 0.4, abs=0.1)

    monthly, daily = bab.compute_bab(returns, membership, rf, today=date(2030, 1, 1))
    assert not monthly.empty and not daily.empty
    assert (monthly["beta_low"] < 1).all() and (monthly["beta_high"] > 1).all()
    assert (monthly["stocks"] == 6).all()
    # The factor is the legs' excess returns, each levered to a beta of one.
    row = monthly.iloc[-1]
    assert row["bab"] == pytest.approx(row["low_excess"] / row["beta_low"] - row["high_excess"] / row["beta_high"])
    # Formed on a month's last trading day, dated on the next month's last day.
    assert all(pd.Timestamp(d) == pd.Timestamp(d) + pd.offsets.MonthEnd(0) for d in monthly["date"])
    assert (pd.to_datetime(monthly["formed_on"]) < pd.to_datetime(monthly["date"])).all()


def test_bab_daily_legs_compound_to_the_monthly_ones():
    returns, membership, rf = _market_world()
    monthly, daily = bab.compute_bab(returns, membership, rf, today=date(2030, 1, 1))
    month = monthly.iloc[-2]
    days = daily[pd.to_datetime(daily["date"]).dt.to_period("M") == pd.Timestamp(month["date"]).to_period("M")]
    rf_days = rep.daily_rf(rf, returns.index).loc[pd.to_datetime(days["date"])].to_numpy()
    low = np.prod(1 + days["low_excess"].to_numpy() + rf_days) - 1
    assert low - (np.prod(1 + rf_days) - 1) == pytest.approx(month["low_excess"])


def test_bab_has_no_look_ahead_and_no_unfinished_month():
    returns, membership, rf = _market_world()
    monthly, daily = bab.compute_bab(returns, membership, rf, today=date(2030, 1, 1))
    cut = pd.Timestamp("2018-06-29")
    changed = returns.copy()
    changed.loc[changed.index > cut] *= -3
    m2, d2 = bab.compute_bab(changed, membership, rf, today=date(2030, 1, 1))
    before = monthly[pd.to_datetime(monthly["date"]) <= cut]
    pd.testing.assert_frame_equal(before.reset_index(drop=True),
                                  m2[pd.to_datetime(m2["date"]) <= cut].reset_index(drop=True))
    # The betas formed at the cut are unchanged too, the returns after it are not.
    july = monthly[monthly["date"] == date(2018, 7, 31)].iloc[0]
    july2 = m2[m2["date"] == date(2018, 7, 31)].iloc[0]
    assert july["beta_low"] == july2["beta_low"] and july["bab"] != july2["bab"]

    last_day = returns.index[-1].date()
    m3, d3 = bab.compute_bab(returns, membership, rf, today=last_day)
    assert m3["date"].max() < last_day.replace(day=1)
    assert d3["date"].max() == last_day


def test_bab_universe_is_the_members_of_the_day():
    returns, membership, rf = _market_world()
    membership.loc[0, "date_added"] = date(2018, 1, 1)
    monthly, _ = bab.compute_bab(returns, membership, rf, today=date(2030, 1, 1))
    assert set(monthly.loc[monthly["formed_on"] < date(2018, 1, 1), "stocks"]) == {5}
    assert set(monthly.loc[monthly["formed_on"] >= date(2018, 1, 1), "stocks"]) == {6}


# ────────────────────────────────────────────────────────────── TSMOM ──────

def test_series_returns_break_across_a_gap():
    values = pd.Series([100.0, 110.0, 121.0],
                       index=pd.to_datetime(["2024-01-02", "2024-01-03", "2024-02-01"]))
    out = ts._series_returns(values)
    assert out.iloc[1] == pytest.approx(0.1)
    assert np.isnan(out.iloc[2])


def test_par_bond_prices_at_par_and_loses_its_duration_when_yields_rise():
    coupon = pd.Series([0.05])
    assert ts.par_bond_price(coupon, pd.Series([0.05]), 10).iloc[0] == pytest.approx(1.0)
    lower = ts.par_bond_price(coupon, pd.Series([0.0501]), 10).iloc[0] - 1
    assert lower == pytest.approx(-0.0001 * 7.8, rel=0.02)  # modified duration of a 10y par bond at 5 %
    assert ts.par_bond_price(pd.Series([0.0]), pd.Series([0.0]), 2).iloc[0] == pytest.approx(1.0)


def test_bond_excess_return_is_the_carry_less_the_bill_when_yields_stay():
    days = pd.to_datetime(["2024-01-02", "2024-01-03"])
    out = ts.bond_returns(pd.Series([5.0, 5.0], index=days), 10, pd.Series([0.0, 0.0001], index=days))
    assert out.iloc[1] == pytest.approx(0.05 / 365 - 0.0001)


def test_instrument_returns_read_currencies_against_the_usd():
    days = pd.to_datetime(["2024-01-02", "2024-01-03"])
    fx = pd.DataFrame({"USD": [1.10, 1.21], "JPY": [160.0, 160.0]}, index=days)
    out = ts.instrument_returns(pd.DataFrame(), fx, pd.DataFrame())
    assert out["eur"].iloc[1] == pytest.approx(0.1)
    assert out["jpy"].iloc[1] == pytest.approx(0.1)
    assert "gbp" not in out


def _trend(drift, years=3, seed=1, vol=0.01):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2018-01-01", periods=252 * years)
    out = pd.Series(drift + rng.normal(0, vol, len(days)), index=days)
    out.iloc[0] = np.nan
    return out


def test_positions_follow_the_sign_of_the_year_and_target_forty_percent():
    up, down = ts.positions(_trend(0.003)), ts.positions(_trend(-0.003))
    assert (up["signal"] == 1).all() and (down["signal"] == -1).all()
    assert up["volatility"].iloc[-1] == pytest.approx(0.01 * np.sqrt(261), rel=0.2)
    assert up["position"].iloc[-1] == pytest.approx(0.40 / up["volatility"].iloc[-1])
    # The first position needs twelve whole months: the first month is partial.
    assert up.index.min() == pd.Period("2019-01", "M")


def test_tsmom_rows_and_aggregates():
    returns = {"sp500": _trend(0.003), "gold": _trend(-0.003, seed=2), "eur": _trend(0.0, seed=3)}
    out = ts.compute_tsmom(returns, today=date(2030, 1, 1))
    monthly = out[out["frequency"] == "monthly"]
    sp = monthly[monthly["portfolio"] == "sp500"]
    assert (sp["tsmom_return"] == sp["position"] * sp["excess_return"]).all()
    # Long the riser, short the faller: both earn.
    assert sp["tsmom_return"].mean() > 0
    assert monthly.loc[monthly["portfolio"] == "gold", "tsmom_return"].mean() > 0
    agg = monthly[monthly["portfolio"] == "all"].set_index("date")
    insts = monthly[monthly["asset_class"].isin(["equity", "commodity", "currency"])
                    & ~monthly["portfolio"].isin(ts.ASSET_CLASSES)]
    mean = insts.groupby("date")["tsmom_return"].mean()
    assert agg["tsmom_return"].to_numpy() == pytest.approx(mean.loc[agg.index].to_numpy())
    assert (agg["instruments"] == 3).all()
    assert set(monthly["portfolio"]) == {"sp500", "gold", "eur", "all", "equity", "commodity", "currency"}
    daily = out[(out["frequency"] == "daily") & (out["portfolio"] == "equity")]
    assert (daily["instruments"] == 1).all()


def test_tsmom_has_no_look_ahead_and_no_unfinished_month():
    base = _trend(0.002)
    out = ts.compute_tsmom({"sp500": base}, today=date(2030, 1, 1))
    cut = pd.Timestamp("2019-06-28")
    changed = base.copy()
    changed[changed.index > cut] = -changed[changed.index > cut]
    out2 = ts.compute_tsmom({"sp500": changed}, today=date(2030, 1, 1))

    def formed_at_cut(frame):
        return frame[(frame["frequency"] == "monthly") & (frame["portfolio"] == "sp500")
                     & (frame["date"] == date(2019, 7, 31))].iloc[0]
    a, b = formed_at_cut(out), formed_at_cut(out2)
    assert (a["signal"], a["position"]) == (b["signal"], b["position"])
    assert a["excess_return"] != b["excess_return"]

    last = base.index[-1].date()
    out3 = ts.compute_tsmom({"sp500": base}, today=last)
    assert out3.loc[out3["frequency"] == "monthly", "date"].max() < last.replace(day=1)
    assert out3.loc[out3["frequency"] == "daily", "date"].max() == last
