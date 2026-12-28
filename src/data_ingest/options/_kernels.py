"""The loops of the option analytics, compiled by numba.

Imported by the functions that call them, on their first call, and not at the
top of a module: importing numba and compiling take a few seconds, which the
DAG files and the CLI must not pay. Compiled again in each new process, since
an image's user may have nowhere to write a cache; `warm_up` compiles
everything at once, for a process that forks workers.

`black`, `american` and `parity` say what each computes and why; here is how.
"""

from __future__ import annotations

import importlib
import types

import numba
import numpy as np

# Dividing by zero gives an infinity, as numpy does, not an error.
_compiled = numba.njit(error_model="numpy")

# --------------------------------------------------------- Let's Be Rational

#: The modules of Let's Be Rational and of its two helper packages.
_LBR_MODULES = ("cody_special.erf_cody", "cody_special.normaldistribution", "piecewise_rational.rationalcubic",
                "py_lets_be_rational.lets_be_rational")


def _compile_lets_be_rational():
    """The package's own code, compiled. It is pure Python, about 25
    microseconds a quote, and its own switch for numba fails: it compiles some
    functions and not those they call. Here every function of its modules is
    compiled as written, in one namespace, so that they call each other's
    compiled versions. Same operations, same bits
    (`test_the_compiled_inversion_is_the_package_s`)."""
    # Not `import a.b as m`: the packages give functions the names of modules.
    modules = [importlib.import_module(name) for name in _LBR_MODULES]
    namespace = {"__name__": "lets_be_rational_compiled", "__builtins__": __builtins__}
    for module in modules:
        namespace.update((k, v) for k, v in vars(module).items() if not k.startswith("__"))
    for module in modules:
        for name, value in vars(module).items():
            if isinstance(value, types.FunctionType) and value.__module__ == module.__name__:
                namespace[name] = _compiled(types.FunctionType(value.__code__, namespace, name, value.__defaults__))
    return namespace["implied_volatility_from_a_transformed_rational_guess"]


_lbr_implied_vol = _compile_lets_be_rational()


@_compiled
def implied_vol(price, forward, strike, ttm, discount, is_call):
    """See `black.implied_vol`: one quote."""
    if not (np.isfinite(price) and np.isfinite(forward) and np.isfinite(strike) and np.isfinite(ttm)
            and np.isfinite(discount)):
        return np.nan
    if price <= 0.0 or forward <= 0.0 or strike <= 0.0 or ttm <= 0.0 or discount <= 0.0:
        return np.nan
    undiscounted = price / discount
    intrinsic = max(forward - strike, 0.0) if is_call else max(strike - forward, 0.0)
    upper = forward if is_call else strike
    if not (intrinsic < undiscounted < upper):
        return np.nan
    vol = _lbr_implied_vol(undiscounted, forward, strike, ttm, 1.0 if is_call else -1.0)
    # Outside its domain the library returns a sentinel (+/-DBL_MAX, a
    # negative value) rather than raising.
    return vol if np.isfinite(vol) and 0.0 < vol < 100.0 else np.nan


@_compiled
def implied_vols(price, forward, strike, ttm, discount, is_call):
    out = np.empty(len(price))
    for i in range(len(price)):
        out[i] = implied_vol(price[i], forward[i], strike[i], ttm[i], discount[i], is_call[i])
    return out


# --------------------------------------------------------------------- tree

#: How far from the mean number of up moves the tree is walked, in units of
#: sqrt(step): 9 standard deviations at least. By Hoeffding's inequality a path
#: leaves that band with a probability below 2 exp(-2 x 4.5^2) = 5e-18 at each
#: step, so what the root misses is far under the rounding of its sum. A call is
#: worth up to the spot, without bound: what it misses is the spot times that
#: probability under the measure of the share, whose up moves have probability
#: `p_star`, so its band goes up to that measure's.
_REACH = 4.5

#: A gap between the American and European prices that is rounding, over the strike.
_NO_PREMIUM = 1e-12

# Unsigned indices: with signed ones numba allows for v[-1] at every access, and
# the loops of `_call_step` and `_put_step` no longer run on several nodes at once.
_ONE = numba.uintp(1)


@_compiled
def _call_step(value, spot, first, count, up, down, scale, dividends_less_strike):
    for j in range(first, first + count):
        held = up * value[j + _ONE] + down * value[j]
        exercised = spot[j] * scale + dividends_less_strike
        value[j] = exercised if exercised > held else held


@_compiled
def _put_step(value, spot, first, count, up, down, scale, strike_less_dividends):
    for j in range(first, first + count):
        held = up * value[j + _ONE] + down * value[j]
        exercised = strike_less_dividends - spot[j] * scale
        value[j] = exercised if exercised > held else held


@_compiled
def _peizer_pratt(z, n):
    """Peizer-Pratt method 2: the binomial probability matching N(z)."""
    x = z / (n + 1.0 / 3.0 + 0.1 / (n + 1.0))
    return 0.5 + np.sign(z) * np.sqrt(max(0.25 - 0.25 * np.exp(-x * x * (n + 1.0 / 6.0)), 0.0))


@_compiled
def _tree(escrowed, rate, dividend_yield, ttm, strike, vol, is_call, later_dividends, spot, value):
    """American and European prices of one quote. `later_dividends[i]` is the
    present value at step i of the dividends still to come; `spot` and `value`
    are room for one more node than there are steps, and one more."""
    steps = len(later_dividends)
    dt = ttm / steps
    sd = vol * np.sqrt(ttm)
    d1 = (np.log(escrowed / strike) + (rate - dividend_yield + 0.5 * vol * vol) * ttm) / sd
    p, p_star = _peizer_pratt(d1 - sd, steps), _peizer_pratt(d1, steps)
    growth, discount = np.exp((rate - dividend_yield) * dt), np.exp(-rate * dt)
    up = growth * p_star / p
    down = (growth - p * up) / (1.0 - p)
    if not (np.isfinite(up) and np.isfinite(down) and up > 0.0 and down > 0.0):
        # So far in the wing that a branch has probability 0 or 1.
        return np.nan, np.nan

    node, ratio = escrowed * np.exp(steps * np.log(down)), up / down
    for j in range(steps + 1):
        spot[j] = node
        value[j] = max(node - strike if is_call else strike - node, 0.0)
        node *= ratio

    p_high = p_star if is_call else p

    # European: the mean of the payoff under the binomial law, whose weights are
    # built from its mode by the ratio of two neighbours, then normalised.
    reach = _REACH * np.sqrt(steps)
    mode = min(int(p * (steps + 1)), steps)
    odds = p / (1.0 - p)
    weight, mass, total = 1.0, 1.0, value[mode]
    for j in range(mode, min(steps, int(p_high * steps + reach) + 1)):
        weight *= odds * (steps - j) / (j + 1)
        mass += weight
        total += weight * value[j + 1]
    weight = 1.0
    for j in range(mode, max(0, int(p * steps - reach)), -1):
        weight *= j / (odds * (steps - j + 1))
        mass += weight
        total += weight * value[j - 1]
    european = total / mass * np.exp(-rate * ttm)

    # American: backward, over the nodes whose value may not be zero and that a
    # path can reach. Node (i, j) is at spot[j] / down^(steps - i).
    weight_up, weight_down = discount * p, discount * (1.0 - p)
    one_step_back, scale = 1.0 / down, 1.0
    if is_call:
        lowest = 0  # the first node worth something
        while lowest <= steps and value[lowest] == 0.0:
            lowest += 1
        for i in range(steps - 1, -1, -1):
            scale *= one_step_back
            dividends_less_strike = later_dividends[i] - strike
            # Its two successors are (i + 1, j) and (i + 1, j + 1); and a
            # dividend to come may make the exercise worth something.
            lowest = max(lowest - 1, 0)
            while lowest > 0 and spot[min(lowest - 1, i)] * scale + dividends_less_strike > 0.0:
                lowest -= 1
            reach = _REACH * np.sqrt(i)
            first, last = max(lowest, int(p * i - reach)), min(i, int(p_high * i + reach) + 1)
            if last >= first:
                _call_step(value, spot, numba.uintp(first), numba.uintp(last - first + 1), weight_up, weight_down,
                           scale, dividends_less_strike)
    else:
        # The last node worth something. Before the expiry, the spot on the
        # same j is higher, and a dividend to come lowers the exercise value.
        # Not when even the down move is a rise, the carry of a step being more
        # than its volatility: every node is then walked.
        highest = steps
        while down <= 1.0 and highest >= 0 and value[highest] == 0.0:
            highest -= 1
        for i in range(steps - 1, -1, -1):
            scale *= one_step_back
            reach = _REACH * np.sqrt(i)
            first, last = max(0, int(p * i - reach)), min(i, highest, int(p * i + reach) + 1)
            if last >= first:
                _put_step(value, spot, numba.uintp(first), numba.uintp(last - first + 1), weight_up, weight_down,
                          scale, strike - later_dividends[i])
    return value[0], european


@_compiled
def trees(escrowed, rate, dividend_yield, ttm, strike, vol, is_call, later_dividends):
    """See `american.tree_prices`."""
    steps = len(later_dividends)
    american, european = np.empty(len(strike)), np.empty(len(strike))
    spot, value = np.empty(steps + 2), np.empty(steps + 2)
    for i in range(len(strike)):
        american[i], european[i] = _tree(escrowed, rate, dividend_yield, ttm, strike[i], vol[i], is_call[i],
                                         later_dividends, spot, value)
    return american, european


@_compiled
def deamericanize(mid, strike, is_call, forward, discount, escrowed, rate, dividend_yield, ttm, later_dividends,
                  tolerance, max_iterations):
    """See `american.deamericanize`: (premium, vol, converged) of each quote."""
    steps = len(later_dividends)
    spot, value = np.empty(steps + 2), np.empty(steps + 2)
    premium, vols, converged = np.zeros(len(mid)), np.full(len(mid), np.nan), np.zeros(len(mid), dtype=np.bool_)
    for i in range(len(mid)):
        vol = implied_vol(mid[i], forward, strike[i], ttm, discount, is_call[i])
        for _ in range(max_iterations):
            if not np.isfinite(vol):
                break
            american, european = _tree(escrowed, rate, dividend_yield, ttm, strike[i], vol, is_call[i],
                                       later_dividends, spot, value)
            gap = american - european
            # The two prices are summed apart: an exercise worth nothing leaves
            # their rounding, not a premium. NaN stays.
            premium[i] = 0.0 if gap < _NO_PREMIUM * strike[i] else gap
            previous, vol = vol, implied_vol(mid[i] - premium[i], forward, strike[i], ttm, discount, is_call[i])
            if abs(vol - previous) < tolerance:
                vols[i], converged[i] = vol, True
                break
    return premium, vols, converged


# ------------------------------------------------------------------- parity


@_compiled
def _robust_sigma(residuals):
    return 1.4826 * np.median(np.abs(residuals - np.median(residuals)))


@_compiled
def huber(x, y, weights, sloped, huber_k, iterations):
    """The weighted Huber regression of `parity._huber` on a constant, and on x
    when `sloped`: (intercept, slope, the slope's variance, residuals). The
    weighted least squares are solved from the means, which keeps them as
    accurate as an orthogonal factorisation: a strike is thousands of times
    its distance to the others'."""
    robust = np.ones(len(y))
    intercept = slope = spread = 0.0
    for _ in range(iterations):
        w = weights * robust
        mass = np.sum(w)
        x_mean, y_mean = np.sum(w * x) / mass, np.sum(w * y) / mass
        new_slope = 0.0
        if sloped:
            new_slope = np.sum(w * (x - x_mean) * (y - y_mean)) / np.sum(w * (x - x_mean) ** 2)
        new_intercept = y_mean - new_slope * x_mean
        # About the means: the intercept alone is far from the data.
        scaled = (y - y_mean - new_slope * (x - x_mean)) * np.sqrt(weights)
        scale = _robust_sigma(scaled)
        settled = (abs(new_intercept - intercept) <= 1e-12 + 1e-12 * abs(intercept)
                   and abs(new_slope - slope) <= 1e-12 + 1e-12 * abs(slope))
        intercept, slope = new_intercept, new_slope
        if scale <= 0.0:
            break
        u = np.abs(scaled) / (huber_k * scale)
        for i in range(len(u)):
            robust[i] = 1.0 if u[i] <= 1.0 else 1.0 / u[i]
        if settled:
            break
    residuals = y - intercept - slope * x
    if sloped:
        w = weights * robust
        s2 = np.sum(w * residuals ** 2) / max(len(y) - 2, 1)
        x_mean = np.sum(w * x) / np.sum(w)
        spread = s2 / np.sum(w * (x - x_mean) ** 2)
    return intercept, slope, spread, residuals


def warm_up() -> None:
    """Compiles every kernel, on inputs of the types the callers pass."""
    one, call = np.array([100.0]), np.array([True])
    implied_vols(np.array([5.0]), one, one, np.array([0.5]), one / 100.0, call)
    later = np.zeros(3)
    trees(100.0, 0.04, 0.0, 0.5, one, np.array([0.2]), call, later)
    deamericanize(np.array([5.0]), one, call, 100.0, 0.98, 100.0, 0.04, 0.0, 0.5, later, 1e-9, 2)
    x = np.arange(5.0)
    huber(x, x, np.ones(5), True, 1.345, 50)
