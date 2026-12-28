"""Black-76 and its inversion, parity fits, discount curves and the
de-Americanization tree (quant-modeling WP 31, §4.6)."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from data_ingest.options import american, black, parity, rates

# ------------------------------------------------------------------ Black


def test_the_compiled_inversion_is_the_package_s():
    """Bit for bit, from the deep wings to the money, for calls and puts in
    and out of the money."""
    from py_lets_be_rational import implied_volatility_from_a_transformed_rational_guess as package

    rng = np.random.default_rng(0)
    n, forward = 5000, 100.0
    strike = forward * np.exp(rng.uniform(-3.0, 3.0, n))
    ttm, vol, is_call = 10 ** rng.uniform(-3.0, 0.7, n), 10 ** rng.uniform(-1.5, 0.5, n), rng.random(n) < 0.5
    price = black.price(forward, strike, ttm, vol, 1.0, is_call)
    intrinsic = np.where(is_call, np.maximum(forward - strike, 0.0), np.maximum(strike - forward, 0.0))
    inside = (price > intrinsic) & (price < np.where(is_call, forward, strike))
    ours = black.implied_vol(price, forward, strike, ttm, 1.0, is_call)
    assert inside.sum() > 2000
    for i in np.flatnonzero(inside):
        theirs = package(price[i], forward, strike[i], ttm[i], 1 if is_call[i] else -1)
        assert ours[i] == theirs or (np.isnan(ours[i]) and not 0.0 < theirs < 100.0)
    assert np.isnan(ours[~inside]).all()


def test_a_vanishing_price_at_the_money_has_a_vol_or_none_but_no_error():
    vol = black.implied_vol([1e-150, 1e-170, 1e-300], 100.0, 100.0, 0.5, 1.0, True)
    assert ((vol >= 0) | np.isnan(vol)).all()


def test_the_pairs_are_the_strikes_quoted_on_both_sides():
    chain = pd.DataFrame([("put", 110.0, 9.0, 9.5), ("call", 100.0, 2.0, 2.2), ("call", 110.0, 0.5, 0.6),
                          ("put", 100.0, 1.0, 1.1), ("call", 90.0, 9.0, 9.1), ("put", 90.0, 0.0, 0.1),
                          ("call", 80.0, np.nan, 20.0), ("put", 80.0, 0.1, 0.2)],
                         columns=["option_type", "strike", "bid", "ask"])
    expected = pd.DataFrame({"bid_c": [2.0, 0.5], "ask_c": [2.2, 0.6], "bid_p": [1.0, 9.0], "ask_p": [1.1, 9.5]},
                            index=pd.Index([100.0, 110.0], name="strike"))
    pd.testing.assert_frame_equal(parity.pairs(chain), expected)


def test_round_trip_to_1e_12_over_the_whole_grid():
    """Black price -> our IV -> price, over |k| <= 3 and T from one day to
    five years, wherever the price carries any time value to invert."""
    forward, discount = 100.0, 0.93
    k = np.linspace(-3.0, 3.0, 121)
    ttm = np.array([1 / 365, 7 / 365, 0.1, 0.5, 1.0, 2.0, 5.0])
    kk, tt = np.meshgrid(k, ttm)
    strike = forward * np.exp(kk)
    for vol in (0.05, 0.2, 0.5, 1.0):
        for is_call in (True, False):
            price = black.price(forward, strike, tt, vol, discount, is_call)
            iv = black.implied_vol(price, forward, strike, tt, discount, is_call)
            intrinsic = np.maximum(forward - strike, 0.0) if is_call else np.maximum(strike - forward, 0.0)
            time_value = price / discount - intrinsic
            # Where the time value is lost to rounding, there is no vol to
            # recover; everywhere else there must be one.
            invertible = (time_value > 1e-11 * np.maximum(price / discount, 1.0)) & (price > 1e-250)
            assert np.isfinite(iv[invertible]).all()
            repriced = black.price(forward, strike, tt, iv, discount, is_call)
            ok = np.isfinite(iv)
            assert np.all(np.abs(repriced[ok] - price[ok]) <= 1e-12 * np.maximum(price[ok], 1.0))
            # Within a standard deviation of the money, every quote inverts.
            assert ok[np.abs(kk) <= vol * np.sqrt(tt)].all()


def test_implied_vol_is_nan_outside_blacks_range():
    # At intrinsic, above the forward, zero, negative, missing.
    prices = np.array([10.0 * 0.95, 110.0 * 0.95 + 0.01, 0.0, -1.0, np.nan])
    iv = black.implied_vol(prices, 110.0, 100.0, 1.0, 0.95, True)
    assert np.isnan(iv).all()


def test_put_and_call_at_one_vol_satisfy_parity():
    c = black.price(105.0, 100.0, 0.7, 0.3, 0.97, True)
    p = black.price(105.0, 100.0, 0.7, 0.3, 0.97, False)
    assert c - p == pytest.approx(0.97 * (105.0 - 100.0), abs=1e-12)


def test_vega_matches_a_finite_difference():
    bump = 1e-6
    numeric = (black.price(100, 90, 1.0, 0.25 + bump, 0.95, True) - black.price(100, 90, 1.0, 0.25 - bump, 0.95, True)) / (2 * bump)
    assert black.vega(100, 90, 1.0, 0.25, 0.95) == pytest.approx(numeric, rel=1e-7)


# ----------------------------------------------------------------- parity


def synthetic_european_chain(forward, discount, ttm, strikes, vol=0.2, skew=-0.3, spread=0.02, seed=0,
                             outliers=()):
    """Calls and puts at Black prices on a skewed smile, quoted around the
    price with relative noise inside a spread; `outliers` strikes get a call
    mid moved by five spreads."""
    rng = np.random.default_rng(seed)
    rows = []
    for k in strikes:
        sigma = vol + skew * np.log(k / forward) * 0.2
        for is_call in (True, False):
            price = float(black.price(forward, k, ttm, sigma, discount, is_call))
            half = max(spread * price, 0.05) / 2.0
            mid = price + rng.uniform(-0.3, 0.3) * half
            if is_call and k in outliers:
                mid += 10.0 * half
            rows.append({"option_type": "call" if is_call else "put", "strike": float(k),
                         "bid": max(mid - half, 0.0), "ask": mid + half})
    return pd.DataFrame(rows)


def test_parity_recovers_forward_and_discount_within_their_error():
    forward, discount = 7250.0, 0.952
    chain = synthetic_european_chain(forward, discount, 1.0, np.arange(6500, 8000, 25.0))
    fit = parity.fit(chain)
    assert fit is not None
    assert abs(fit.discount - discount) < 4 * fit.discount_se + 1e-4
    assert fit.forward == pytest.approx(forward, rel=2e-4)
    assert fit.dispersion < fit.half_band


def test_parity_flags_the_outliers_and_resists_them():
    forward, discount = 7250.0, 0.952
    strikes = np.arange(6500, 8000, 25.0)
    bad = (7000.0, 7300.0, 7600.0)
    chain = synthetic_european_chain(forward, discount, 1.0, strikes, outliers=bad)
    fit = parity.fit(chain)
    assert set(bad) <= set(fit.outlier_strikes)
    assert fit.forward == pytest.approx(forward, rel=3e-4)


def test_parity_with_a_given_discount_fits_the_forward_alone():
    forward, discount = 725.0, 0.995
    chain = synthetic_european_chain(forward, discount, 0.1, np.arange(650, 800, 1.0))
    fit = parity.fit(chain, discount=discount)
    assert fit.discount == discount and fit.discount_se == 0.0
    assert fit.forward == pytest.approx(forward, abs=0.05)


def test_parity_needs_enough_two_sided_pairs():
    chain = synthetic_european_chain(100.0, 0.99, 0.5, [95.0, 100.0, 105.0])
    assert parity.fit(chain) is None
    one_sided = synthetic_european_chain(100.0, 0.99, 0.5, np.arange(80, 120, 1.0))
    one_sided.loc[one_sided["option_type"] == "put", "bid"] = 0.0
    assert parity.fit(one_sided) is None


# ------------------------------------------------------------------ rates


def test_parity_curve_keeps_reliable_nodes_and_drops_outliers():
    nodes = [(t, np.exp(-0.045 * t), 0.0001 * t, 0.2) for t in (0.1, 0.25, 0.5, 1.0, 2.0)]
    nodes.append((0.75, np.exp(-0.10 * 0.75), 0.0001, 0.2))      # far from its neighbours
    nodes.append((0.01, np.exp(-0.5 * 0.01), 0.00001, 0.2))      # too short
    nodes.append((0.3, np.exp(-0.045 * 0.3), 0.01, 0.2))         # slope too uncertain
    nodes.append((0.4, np.exp(-0.045 * 0.4), 0.0001, 2.0))       # dispersion too wide
    curve = rates.from_parity(nodes, date(2026, 11, 25))
    assert curve.source == "parity"
    assert list(np.round(curve.ttm, 6)) == [0.1, 0.25, 0.5, 1.0, 2.0]
    assert curve.rate(0.6) == pytest.approx(0.045)
    assert curve.discount(5.0) == pytest.approx(np.exp(-0.045 * 5.0))  # flat beyond the last node


def _node(ttm, rate, rate_se):
    discount = np.exp(-rate * ttm)
    return ttm, discount, rate_se * discount * ttm, 0.2


def test_am_and_pm_nodes_of_one_date_are_one_node():
    """#86, the figures of 2026-12-14: SPX's 2027-12-17 (09:30) at 513.0 bp,
    known to 4.3 bp, and XSP's (16:00) at 492.1 bp, known to 16.4 bp. Every
    American expiry of that date settles at 16:00 and read XSP's alone."""
    am, pm = 367.7291667 / 365, 368.0 / 365
    others = [_node(0.5, 0.0500, 1e-4), _node(2.0, 0.0512, 1e-4), _node(3.0, 0.0512, 1e-4)]
    spx, xsp = _node(am, 0.05130, 4.3e-4), _node(pm, 0.04921, 16.4e-4)
    curve = rates.from_parity([xsp, spx] + others, date(2026, 12, 14))
    assert len(curve.ttm) == 4 and np.diff(curve.ttm).min() >= rates.NODE_MERGE_WINDOW
    weight = np.array([4.3, 16.4]) ** -2.0
    expected = float(weight @ [0.05130, 0.04921] / weight.sum())
    node = int(np.argmin(np.abs(curve.ttm - am)))
    assert am < curve.ttm[node] < pm and curve.zero_rate[node] == pytest.approx(expected, abs=1e-12)
    # What SPY reads is SPX's rate, within SPX's own standard error.
    assert abs(curve.rate(pm) - 0.05130) < 4.3e-4
    assert abs(curve.rate(pm) - curve.rate(am)) < 1e-6


def test_merging_nodes_keeps_a_straight_curve_and_distinct_dates():
    line = [(0.1 + 0.001 * i, 0.04 + 0.01 * (0.1 + 0.001 * i)) for i in range(3)]  # 8.8 hours apart
    nodes = [_node(t, r, se) for (t, r), se in zip(line, (1e-4, 5e-4, 2e-4))]
    # The 16:00 settlement of a day and the 09:30 of the next: two dates.
    nodes += [_node(1.0, 0.05, 1e-4), _node(1.0 + 17.5 / 24 / 365, 0.05, 1e-4)]
    curve = rates.from_parity(nodes, date(2026, 12, 14))
    assert np.diff(curve.ttm).min() >= rates.NODE_MERGE_WINDOW
    short = curve.ttm < 0.5
    assert 1 <= short.sum() < 3 and (~short).sum() == 2
    assert curve.zero_rate[short] == pytest.approx(0.04 + 0.01 * curve.ttm[short], abs=1e-12)


def test_parity_curve_needs_three_nodes():
    assert rates.from_parity([(0.5, 0.98, 0.0001, 0.1), (1.0, 0.96, 0.0001, 0.1)], date(2026, 11, 25)) is None


def test_fred_curve_converts_to_continuous_rates():
    curve = rates.from_fred({"SOFR": (date(2026, 11, 24), 3.94), "DGS1": (date(2026, 11, 24), 4.59)})
    assert curve.source == "fred" and curve.as_of == date(2026, 11, 24)
    assert curve.rate(1 / 365) == pytest.approx(np.log1p(0.0394 / 360) * 365)
    assert curve.rate(1.0) == pytest.approx(2 * np.log1p(0.0459 / 2))
    assert rates.from_fred({}) is None


# ------------------------------------------------------------------- tree


def test_leisen_reimer_american_put_matches_the_reference():
    """S = K = 100, r = 5 %, sigma = 20 %, T = 1: 6.0904 (Leisen & Reimer
    1996, a 15,000-step binomial reference)."""
    carry = american.Carry(spot=100.0, rate=0.05)
    am, eu = american.tree_prices(carry, 1.0, [100.0], [0.2], [False], steps=401)
    assert am[0] == pytest.approx(6.0904, abs=2e-3)
    assert eu[0] == pytest.approx(black.price(carry.forward(1.0), 100.0, 1.0, 0.2, carry.discount(1.0), False), abs=1e-4)


def test_an_american_call_without_dividends_is_european():
    carry = american.Carry(spot=100.0, rate=0.05)
    am, eu = american.tree_prices(carry, 1.0, [80.0, 100.0, 120.0], [0.3] * 3, [True] * 3)
    assert np.allclose(am, eu, atol=1e-12)


def _peizer_pratt(z, n):
    x = z / (n + 1.0 / 3.0 + 0.1 / (n + 1.0))
    return 0.5 + np.sign(z) * np.sqrt(np.maximum(0.25 - 0.25 * np.exp(-x * x * (n + 1.0 / 6.0)), 0.0))


def _tree_step_by_step(carry, ttm, strike, vol, is_call, steps=american.STEPS):
    """The tree as its formulas read, every node's spot computed afresh and
    one time step at a time over all the quotes: what `tree_prices` was before
    it was compiled."""
    strike, vol, is_call = np.asarray(strike)[:, None], np.asarray(vol)[:, None], np.asarray(is_call)[:, None]
    dt, r, q = ttm / steps, carry.rate, carry.dividend_yield
    escrowed = carry.spot - carry.dividends_pv(ttm)
    sd = vol * np.sqrt(ttm)
    d1 = (np.log(escrowed / strike) + (r - q + 0.5 * vol * vol) * ttm) / sd
    p, p_star = _peizer_pratt(d1 - sd, steps), _peizer_pratt(d1, steps)
    growth, discount = np.exp((r - q) * dt), np.exp(-r * dt)
    up = growth * p_star / p
    down = (growth - p * up) / (1.0 - p)

    def spot(i):
        j = np.arange(i + 1)[None, :]
        return escrowed * np.exp(i * np.log(down) + j * (np.log(up) - np.log(down)))

    def payoff(s):
        return np.where(is_call, np.maximum(s - strike, 0.0), np.maximum(strike - s, 0.0))

    am = eu = payoff(spot(steps))
    for i in range(steps - 1, -1, -1):
        am = discount * (p * am[:, 1:] + (1.0 - p) * am[:, :-1])
        eu = discount * (p * eu[:, 1:] + (1.0 - p) * eu[:, :-1])
        am = np.maximum(am, payoff(spot(i) + carry.dividends_pv(ttm, after=i * dt)))
    return am[:, 0], eu[:, 0]


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
@pytest.mark.parametrize("ttm", [1 / 365, 0.02, 0.25, 1.06, 5.0])
@pytest.mark.parametrize("carry", [
    american.Carry(spot=700.0, rate=0.045, dividends=((0.0015, 1.9), (0.31, 1.8), (0.56, 1.9), (0.81, 1.9))),
    american.Carry(spot=700.0, rate=0.045, dividend_yield=0.011),
    american.Carry(spot=700.0, rate=-0.004),
])
def test_the_compiled_tree_gives_the_prices_of_its_formulas(carry, ttm):
    """Calls and puts from a fifth of the spot to three times it, at vols of
    2 % to 300 %, the wings where a branch's probability rounds to 0 or 1
    included: these have no price in either."""
    strike, vol, is_call = (a.ravel() for a in np.meshgrid(
        np.linspace(140.0, 2100.0, 29), [0.02, 0.1, 0.2, 0.5, 1.0, 3.0], [True, False]))
    for ours, reference in zip(american.tree_prices(carry, ttm, strike, vol, is_call),
                               _tree_step_by_step(carry, ttm, strike, vol, is_call)):
        assert np.array_equal(np.isnan(ours), np.isnan(reference))
        assert np.isfinite(ours).any()
        np.testing.assert_allclose(ours, reference, rtol=1e-10, atol=1e-9)


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
@pytest.mark.parametrize("rate", [0.0509, 0.12, -0.03])
def test_the_compiled_tree_holds_when_every_move_is_a_rise(rate):
    """A vol under the carry of a step: even the down move goes up, and a put
    worth nothing at the expiry was worth exercising before. The fixed point
    comes here on a put quoted under its exercise value."""
    carry = american.Carry(spot=717.0, rate=rate, dividends=tuple((0.05 + 0.25 * i, 10.0) for i in range(12)))
    strike, vol, is_call = (a.ravel() for a in np.meshgrid(
        np.linspace(560.0, 900.0, 35), [0.0008, 0.0017, 0.004, 0.01], [True, False]))
    for ours, reference in zip(american.tree_prices(carry, 2.92, strike, vol, is_call),
                               _tree_step_by_step(carry, 2.92, strike, vol, is_call)):
        assert np.array_equal(np.isnan(ours), np.isnan(reference))
        np.testing.assert_allclose(ours, reference, rtol=1e-9, atol=1e-9)


def test_an_exercise_worth_nothing_leaves_no_premium():
    """The American and European prices are summed apart: their rounding is not a premium."""
    strike = np.arange(600.0, 700.0, 5.0)
    carry, call = american.Carry(spot=700.0, rate=0.045), np.full(20, True)
    mid, _ = american.tree_prices(carry, 0.1, strike, np.full(20, 0.2), call)
    assert (american.deamericanize(mid, strike, call, carry, 0.1).early_exercise_premium == 0.0).all()


@pytest.mark.parametrize("carry", [
    american.Carry(spot=700.0, rate=0.045, dividends=((0.06, 1.9), (0.31, 1.8), (0.56, 1.9), (0.81, 1.9))),
    american.Carry(spot=700.0, rate=0.045, dividend_yield=0.011),
])
def test_deamericanization_recovers_sigma_and_blacks_price(carry):
    """Synthetic American prices at a known sigma and known dividends: the
    de-Americanization finds sigma again, and its European price is Black's."""
    ttm, sigma = 1.06, 0.21
    strike = np.arange(500.0, 900.0, 10.0)
    forward = carry.forward(ttm)
    is_call = strike >= forward
    am, _ = american.tree_prices(carry, ttm, strike, np.full(strike.shape, sigma), is_call)
    result = american.deamericanize(am, strike, is_call, carry, ttm)
    assert result.converged.all()
    assert np.abs(result.implied_vol - sigma).max() < 1e-5
    reference = black.price(forward, strike, ttm, sigma, carry.discount(ttm), is_call)
    assert np.abs(result.price_european - reference).max() < 2e-3
    assert (result.early_exercise_premium >= 0).all()
    assert result.early_exercise_premium[~is_call].max() > 0.1  # puts carry a premium at 4.5 %
