"""The compiled loops against the plain code they stand for (options/_kernels.py)."""

import numpy as np
import pytest

from data_ingest.options import _kernels, parity


@pytest.mark.parametrize("sloped", [False, True])
@pytest.mark.parametrize("seed", range(6))
def test_the_compiled_regression_is_the_one_of_numpy(seed, sloped):
    """On the scales of an ^SPX expiry, with wrong quotes and unequal weights."""
    rng = np.random.default_rng(seed)
    x = np.sort(rng.choice(np.arange(3000.0, 9000.0, 5.0), size=[4, 5, 12, 60, 200, 400][seed], replace=False))
    y = 6870.0 - 0.995 * x * sloped + rng.normal(0.0, 0.3, len(x))
    y[:: 7] += 15.0
    weights = 1.0 / rng.uniform(0.05, 12.0, len(x)) ** 2
    design = np.column_stack([np.ones_like(x), x]) if sloped else np.ones((len(x), 1))
    coef, covariance, residuals = parity._huber(design, y, weights)
    intercept, slope, slope_variance, ours = _kernels.huber(x, y, weights, sloped, parity.HUBER_K, parity.HUBER_ITERATIONS)
    assert intercept == pytest.approx(coef[0], rel=1e-10)
    np.testing.assert_allclose(ours, residuals, atol=1e-7)
    if sloped:
        assert slope == pytest.approx(coef[1], rel=1e-10)
        assert slope_variance == pytest.approx(covariance[1, 1], rel=1e-6)


def test_the_regression_of_points_on_the_line_is_the_line():
    x = np.array([90.0, 95.0, 100.0, 105.0, 110.0])
    intercept, slope, variance, residuals = _kernels.huber(x, 99.0 - 0.99 * x, np.ones(5), True, parity.HUBER_K, 50)
    assert (intercept, slope) == pytest.approx((99.0, -0.99), rel=1e-12)
    assert variance < 1e-20 and np.abs(residuals).max() < 1e-10
