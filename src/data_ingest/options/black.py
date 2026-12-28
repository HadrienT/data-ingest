"""Black-76 on the forward, and its inversion by Jäckel's "Let's Be Rational".

Every price here is the option's price today, `DF * E[payoff]`, against the
forward F to the expiry and the discount factor DF to the settlement:

    C = DF [F N(d1) - K N(d2)],  P = DF [K N(-d2) - F N(-d1)],
    d1 = (ln(F / K) + sigma^2 T / 2) / (sigma sqrt(T)),  d2 = d1 - sigma sqrt(T).

The implied vol is the sigma this formula maps to an observed price: a
quoting convention, which needs F and DF and no model of the dynamics.
"""

from __future__ import annotations

import functools
import importlib
import math
import types

import numpy as np
from scipy.special import ndtr


def _d1_d2(forward, strike, vol, ttm):
    sd = vol * np.sqrt(ttm)
    d1 = (np.log(forward / strike) + 0.5 * sd * sd) / sd
    return d1, d1 - sd


def price(forward, strike, ttm, vol, discount, is_call):
    """Black-76 price, vectorised over every argument."""
    forward, strike, ttm, vol, discount, is_call = np.broadcast_arrays(
        *(np.asarray(a, dtype=float) for a in (forward, strike, ttm, vol, discount)), np.asarray(is_call, dtype=bool)
    )
    d1, d2 = _d1_d2(forward, strike, vol, ttm)
    call = forward * ndtr(d1) - strike * ndtr(d2)
    put = strike * ndtr(-d2) - forward * ndtr(-d1)
    return discount * np.where(is_call, call, put)


def vega(forward, strike, ttm, vol, discount):
    """dPrice/dsigma, the same for a call and a put."""
    forward, strike, ttm, vol, discount = (np.asarray(a, dtype=float) for a in (forward, strike, ttm, vol, discount))
    d1, _ = _d1_d2(forward, strike, vol, ttm)
    return discount * forward * np.exp(-0.5 * d1 * d1) / math.sqrt(2.0 * math.pi) * np.sqrt(ttm)


def implied_vol(option_price, forward, strike, ttm, discount, is_call) -> np.ndarray:
    """The Black-76 vol of each price, NaN where there is none.

    There is none when the undiscounted price is outside Black's range, at or
    below the intrinsic value max(F - K, 0) (calls) or above F (calls) or K
    (puts), or when an input is missing. Let's Be Rational reaches machine
    precision in two iterations everywhere else, wings included (Jäckel
    2015), so no tolerance or fallback is needed.
    """
    args = np.broadcast_arrays(
        *(np.asarray(a, dtype=float) for a in (option_price, forward, strike, ttm, discount)),
        np.asarray(is_call, dtype=bool),
    )
    flat = [np.array(a).ravel() for a in args]  # copies: numba warns of what broadcasting returns
    return _compiled_inversion()(*flat).reshape(args[0].shape)


#: The modules of Let's Be Rational and of its two helper packages.
_LBR_MODULES = ("cody_special.erf_cody", "cody_special.normaldistribution", "piecewise_rational.rationalcubic",
                "py_lets_be_rational.lets_be_rational")


@functools.lru_cache(maxsize=None)
def _compiled_inversion():
    """The loop of `implied_vol` over the package's own code, compiled by
    numba once per process, on the first inversion (4 s).

    The package is pure Python, about 25 microseconds a quote, and its own
    switch for numba fails: it compiles some functions and not those they
    call. Here every function of its modules is compiled as written, in one
    namespace, so that they call each other's compiled versions. Same
    operations, same bits (`test_the_compiled_inversion_is_the_package_s`)."""
    import numba

    # Dividing by zero gives an infinity, as numpy's scalars do, not an error.
    compiled = numba.njit(error_model="numpy")
    # Not `import a.b as m`: the packages give functions the names of modules.
    modules = [importlib.import_module(name) for name in _LBR_MODULES]
    namespace = {"__name__": "lets_be_rational_compiled", "__builtins__": __builtins__}
    for module in modules:
        namespace.update((k, v) for k, v in vars(module).items() if not k.startswith("__"))
    for module in modules:
        for name, value in vars(module).items():
            if isinstance(value, types.FunctionType) and value.__module__ == module.__name__:
                namespace[name] = compiled(types.FunctionType(value.__code__, namespace, name, value.__defaults__))
    lbr_implied_vol = namespace["implied_volatility_from_a_transformed_rational_guess"]

    @compiled
    def invert(price, forward, strike, ttm, discount, is_call):
        out = np.full(len(price), np.nan)
        for i in range(len(price)):
            p, f, k, t, df = price[i], forward[i], strike[i], ttm[i], discount[i]
            if not (np.isfinite(p) and np.isfinite(f) and np.isfinite(k) and np.isfinite(t) and np.isfinite(df)):
                continue
            if p <= 0.0 or f <= 0.0 or k <= 0.0 or t <= 0.0 or df <= 0.0:
                continue
            undiscounted = p / df
            intrinsic = max(f - k, 0.0) if is_call[i] else max(k - f, 0.0)
            upper = f if is_call[i] else k
            if not (intrinsic < undiscounted < upper):
                continue
            vol = lbr_implied_vol(undiscounted, f, k, t, 1.0 if is_call[i] else -1.0)
            # Outside its domain the library returns a sentinel (+/-DBL_MAX,
            # a negative value) rather than raising.
            if np.isfinite(vol) and 0.0 < vol < 100.0:
                out[i] = vol
        return out

    return invert
