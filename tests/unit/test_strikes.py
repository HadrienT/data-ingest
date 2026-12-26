"""Strikes no listed contract can have (#124): the rule, and what
options-chain-iv does with the two sessions of the issue."""

from datetime import date

import numpy as np
import pandas as pd
import pytest
from synthetic_options import RATE, SPOT, SPY_SPOT, day_inputs, quotes, spx_chain, spy_chain, ttm_to

from data_ingest.options import history_checks, strikes
from data_ingest.sources import _chain_history as history
from data_ingest.sources import options_chain_iv as iv
from data_ingest.sources.options_chain_iv import Flag

#: The filter docs/sources.md recommends.
RECOMMENDED = 247


@pytest.mark.parametrize("root, listed, corrupt", [
    ("SPX", [100.0, 5000.0, 5005.0, 15000.0], [180.80, 5001.0, 5002.5, 1_265_091.25, 0.0, -5.0, np.nan, np.inf]),
    ("SPXW", [5005.0], [5628.0, 1206.0]),
    ("SPXO", [7205.0], [7201.0]),
    ("SPX/SPXW", [3000.0], [3001.0]),
    ("XSP", [500.0, 501.0, 502.5], [500.25, 180.80]),
    # No grid but the OSI symbol's: an adjusted strike is a real contract's.
    ("SPY", [500.0, 500.5, 63.63], [180.8001, 1_265_091.25, 100_000.0]),
    ("SPXC", [151.0, 212.5], [100_000.0]),  # a stock, not an index option
    ("NVDA", [114.29, 1.167], [0.0005]),
])
def test_the_grid_of_each_root(root, listed, corrupt):
    assert not strikes.off_grid(root, listed).any()
    assert strikes.off_grid(root, corrupt).all()


def test_rows_are_checked_by_their_own_root():
    chain = pd.DataFrame({"root": ["SPX", "SPY", "XSP", "SPX"], "strike": [5001.0, 501.0, 501.0, 5000.0]},
                         index=[7, 3, 3, 1])
    assert list(strikes.off_grid_rows(chain)) == [True, False, False, False]
    assert strikes.off_grid_rows(chain.iloc[:0]).shape == (0,)


# ------------------------------------------------ the sessions of the issue

#: Strikes of the issue: 2024-07-09's go from 180.80 to 1,265,091.25,
#: 2023-08-16's from 1,206 to 5,628. The others are made up between them.
SESSIONS = {
    date(2024, 7, 9): (5577.0, [180.80, 2790.40, 5311.25, 5588.75, 5702.10, 24_310.55, 1_265_091.25]),
    date(2023, 8, 16): (4404.0, [1206.0, 3987.0, 4391.0, 4407.0, 4512.0, 5628.0]),
}


def _session(day):
    """^SPX's chain of `day` (SPXW, four expiries) at the index's level, and
    the same with the issue's strikes, quoted as ordinary options: two-sided,
    tight, at a price that inverts."""
    level, corrupt = SESSIONS[day]
    clean, bad = [], []
    for i, days in enumerate((17, 164, 346, 528)):
        expiry = date.fromordinal(day.toordinal() + days)
        ttm = iv.years_between(iv.valuation_time(day), iv.settlement_time(expiry, "pm"))
        forward, discount = level * np.exp((RATE - 0.011) * ttm), np.exp(-RATE * iv.payment_years(day, expiry))
        listed = np.arange(round(level * 0.9 / 25) * 25.0, level * 1.1, 25.0)
        clean.append(quotes("^SPX", "SPXW", expiry, forward, discount, ttm, listed, seed=i))
        # Their price is another strike's, as a scrambled row's would be.
        elsewhere = quotes("^SPX", "SPXW", expiry, forward, discount, ttm, listed[:len(corrupt)] + 200.0, seed=9 + i)
        bad.append(elsewhere.assign(strike=np.repeat(corrupt, 2)))
    clean = pd.concat(clean, ignore_index=True).assign(date=day)
    mixed = pd.concat([*bad, clean], ignore_index=True).assign(date=day)
    return clean, mixed


def _compute(day, chain):
    return iv.compute(day_inputs(chain, day=day, valuation=iv.valuation_time(day), closes={"^GSPC": SESSIONS[day][0]}))


@pytest.mark.parametrize("day", list(SESSIONS))
def test_an_impossible_strike_is_flagged_and_passes_no_filter(day):
    _, mixed = _session(day)
    rows, _ = _compute(day, mixed)
    corrupt = rows["strike"].isin(SESSIONS[day][1])
    # One side of each strike at least, on each of the four expiries.
    assert corrupt.sum() >= 4 * len(SESSIONS[day][1])
    assert ((rows["flags"] & int(Flag.OFF_GRID_STRIKE)) != 0).equals(corrupt)
    assert (rows.loc[corrupt, "flags"] & RECOMMENDED != 0).all()
    assert rows.loc[corrupt, ["implied_vol", "price_european", "vega"]].isna().all().all()
    assert rows.loc[corrupt, "mid"].notna().all()  # the quote stays as it was
    assert (rows.loc[~corrupt, "flags"] & RECOMMENDED == 0).any()


@pytest.mark.parametrize("day", list(SESSIONS))
def test_impossible_strikes_move_no_other_number(day):
    clean, mixed = _session(day)
    expected, expected_day = _compute(day, clean)
    rows, computed = _compute(day, mixed)
    assert computed.loads[0]["curve_source"] == "parity"
    rows = rows[rows["flags"] & int(Flag.OFF_GRID_STRIKE) == 0].reset_index(drop=True)
    pd.testing.assert_frame_equal(rows, expected)
    pd.testing.assert_frame_equal(computed.expiries.drop(columns="n_quotes"),
                                  expected_day.expiries.drop(columns="n_quotes"))


def test_a_stored_index_chain_gives_the_same_curve_with_impossible_strikes():
    day = date(2024, 7, 9)
    clean, mixed = _session(day)
    pillars = np.array([0.02, 0.05, 0.08])
    curves = [iv.history_curve(chain, iv.valuation_time(day), day) for chain in (clean, mixed)]
    assert None not in curves
    assert np.array_equal(*(curve.discount(pillars) for curve in curves))


def test_an_etf_s_impossible_strike_is_flagged_too():
    chain = pd.concat([spx_chain(), spy_chain(expiries=(date(2027, 1, 15),))], ignore_index=True)
    chain = chain[chain["root"] != "SPXO"]
    spy = chain[chain["root"] == "SPY"]
    extra = spy[(spy["strike"] - SPY_SPOT).abs() < 20].head(2).assign(strike=1_265_091.25)
    expected, expected_day = iv.compute(day_inputs(chain))
    rows, day = iv.compute(day_inputs(pd.concat([chain, extra], ignore_index=True)))
    corrupt = rows["strike"] == 1_265_091.25
    assert corrupt.any() and (rows.loc[corrupt, "flags"] & int(Flag.OFF_GRID_STRIKE | Flag.IV_FAILED)
                              == int(Flag.OFF_GRID_STRIKE | Flag.IV_FAILED)).all()
    pd.testing.assert_frame_equal(rows[~corrupt].reset_index(drop=True), expected)
    pd.testing.assert_frame_equal(day.expiries.drop(columns="n_quotes"), expected_day.expiries.drop(columns="n_quotes"))


# ------------------------------------------------------- the stored chains


def test_the_history_counts_and_logs_the_strikes_it_stores_as_given(caplog):
    day = date(2024, 7, 9)
    _, mixed = _session(day)
    with caplog.at_level("WARNING", logger="data_ingest.chain_history"):
        stored = history.finish(mixed, "thetadata", "file")
    corrupt = 2 * 4 * len(SESSIONS[day][1])
    assert len(stored) == len(mixed)
    assert f"{corrupt} rows with a strike off the listed grid" in caplog.text
    (stat,) = history_checks.day_stats(stored)
    assert stat["off_grid"] == corrupt


def test_a_clean_chain_logs_nothing(caplog):
    ttm = ttm_to(date(2027, 1, 15))
    chain = quotes("^SPX", "SPXW", date(2027, 1, 15), SPOT, 0.99, ttm, np.arange(7000.0, 7400.0, 5.0))
    history.finish(chain, "thetadata", "file")
    assert "grid" not in caplog.text
