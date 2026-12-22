"""The parity outliers of a European expiry (options/parity.py, #114)."""

import numpy as np
import pandas as pd
import pytest

from data_ingest.options import parity

FORWARD, DISCOUNT = 6900.0, 0.995


def chain(shift=None, near_noise=0.05, seed=0):
    """C - P on the parity line, on strikes from -10 % to +4 % of the forward,
    the way SPXW is quoted: a point wide on both sides near the money, 24
    points wide on the leg in the money beyond 2 %. `shift(k)` moves the mid
    of the in-the-money leg of the strike at log-moneyness k."""
    rng = np.random.default_rng(seed)
    rows = []
    for strike in np.arange(6250.0, 7180.0, 5.0):
        k = np.log(strike / FORWARD)
        parity_value = DISCOUNT * (FORWARD - strike)
        otm = 40.0 * np.exp(-abs(k) / 0.03)
        call = max(parity_value, 0.0) + otm
        put = call - parity_value
        itm_width = 24.0 if abs(k) > 0.02 else 1.8
        call_width, put_width = (itm_width, 1.0) if k < 0 else (1.0, itm_width)
        moved = (shift(k) if shift else 0.0) + rng.normal(0.0, near_noise)
        call, put = (call + moved, put) if k < 0 else (call, put + moved)
        for side, mid, width in (("call", call, call_width), ("put", put, put_width)):
            half = min(width / 2.0, 0.9 * mid)
            rows.append({"option_type": side, "strike": strike, "bid": mid - half, "ask": mid + half})
    return pd.DataFrame(rows)


def near(strikes):
    return strikes[np.abs(np.log(strikes / FORWARD)) < 0.02]


def test_wings_off_the_line_do_not_flag_the_strikes_near_the_money():
    """#114, ^SPX on 2025-10-29: most pairs are wide wings whose mids sit 4
    points off parity on one side. The median residual is theirs, and the
    strikes near the money, on the line, were the ones flagged."""
    fit = parity.fit(chain(lambda k: 4.0 if k < -0.02 else 0.0), DISCOUNT)
    assert fit.forward == pytest.approx(FORWARD, abs=0.5)
    assert len(near(fit.outlier_strikes)) == 0
    # A third of a 12-point half-spread is within what the wing's quotes say.
    assert len(fit.outlier_strikes) == 0


def test_a_tight_expiry_does_not_flag_what_its_quotes_allow():
    """Residuals of a few hundredths of the half-spread: four times that is
    still well inside the quotes."""
    fit = parity.fit(chain(lambda k: 0.3 if abs(k + 0.01) < 0.002 else 0.0, near_noise=0.01), DISCOUNT)
    assert len(fit.outlier_strikes) == 0


@pytest.mark.parametrize("k", [-0.05, -0.01, 0.005, 0.03])
def test_a_wrong_quote_is_flagged_wherever_it_is(k):
    """A mid off by 0.8 of the pair's half-spread, inside the bid/ask bounds."""
    strike = 5.0 * round(FORWARD * np.exp(k) / 5.0)
    at = np.log(strike / FORWARD)
    half_spread = 12.5 if abs(at) > 0.02 else 1.4
    fit = parity.fit(chain(lambda x: 0.8 * half_spread if abs(x - at) < 1e-9 else 0.0), DISCOUNT)
    assert list(fit.outlier_strikes) == [strike] and fit.bound_violations == 0


def test_a_block_of_wrong_quotes_is_flagged_and_does_not_flag_the_others():
    """The line is fitted on points that may be the bad ones: a third of the
    strikes near the money, all off on the same side, neither pull it to
    themselves nor get the good ones flagged."""
    fit = parity.fit(chain(lambda k: 3.0 if 0.005 < k < 0.02 else 0.0), DISCOUNT)
    k = np.log(fit.outlier_strikes / FORWARD)
    assert len(k) > 10 and ((k > 0.005) & (k < 0.02)).all()
    assert fit.forward == pytest.approx(FORWARD, abs=0.5)


def test_a_pair_beyond_its_bounds_is_always_an_outlier():
    """Whatever the usual residual of the expiry."""
    residuals = np.array([1.1, 0.9, -0.9, 0.8, -0.95])
    assert list(parity.outliers(residuals, np.ones(5))) == [True, False, False, False, False]
