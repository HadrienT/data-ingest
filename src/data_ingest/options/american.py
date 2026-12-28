"""De-Americanization of American option quotes on a Leisen-Reimer tree.

What OptionMetrics does on a Cox-Ross-Rubinstein tree, with the same aim:
turn an American quote into the European price Black's formula can invert.

    early_exercise_premium(sigma) = American_tree(sigma) - European_tree(sigma)
    price_european = mid - early_exercise_premium(sigma*)
    sigma* = Black^-1(price_european)

sigma* is found as the fixed point of sigma -> Black^-1(mid - premium(sigma)),
started at Black^-1(mid). At the fixed point the American tree reprices the
mid at sigma* up to the tree's own European bias, and taking the premium as
a difference of two prices on one tree cancels that bias to first order (a
control variate: Burkovska, Glau, Mahlstedt & Wohlmuth 2018 measure the
method's error). The premium varies slowly with sigma, so the iteration
contracts in a few steps.

The tree is Leisen-Reimer's (1996), whose price is smooth in sigma and
converges in O(1/n^2), on an odd number of steps. Dividends:
- a continuous yield `q` (an index ETF, from prices.dividend_yields);
- or discrete cash dividends (a stock), in the escrowed model: the tree runs
  on S* = S - PV(dividends to the expiry), and a node's exercise value adds
  back the present value of the dividends still to come, so that a call is
  exercised at the right dates.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence, Tuple

import numpy as np

#: Tree steps (odd, as Leisen-Reimer requires).
STEPS = 201
#: The fixed point stops when sigma moves less than this...
TOLERANCE = 1e-9
#: ...or after this many passes, the quote being flagged when it has not.
MAX_ITERATIONS = 30


@dataclass(frozen=True)
class Carry:
    """What drives one expiry's forward on an American underlying."""

    spot: float
    #: Continuously compounded rate to the expiry, -ln(DF) / T.
    rate: float
    #: Continuous dividend yield.
    dividend_yield: float = 0.0
    #: Discrete cash dividends as (time in years, amount), within (0, T].
    dividends: Sequence[Tuple[float, float]] = field(default_factory=tuple)

    def dividends_pv(self, ttm: float, after: float = 0.0) -> float:
        """Present value at time `after` of the dividends paid in (after, ttm]."""
        return float(sum(a * np.exp(-self.rate * (t - after)) for t, a in self.dividends if after < t <= ttm))

    def dividends_pv_at(self, ttm: float, after: np.ndarray) -> np.ndarray:
        """`dividends_pv` at each time of `after`."""
        total = np.zeros(len(after))
        for t, amount in self.dividends:
            if t <= ttm:
                total += np.where(after < t, amount * np.exp(-self.rate * (t - after)), 0.0)
        return total

    def forward(self, ttm: float) -> float:
        escrowed = self.spot - self.dividends_pv(ttm)
        return escrowed * np.exp((self.rate - self.dividend_yield) * ttm)

    def discount(self, ttm: float) -> float:
        return float(np.exp(-self.rate * ttm))


def tree_prices(carry: Carry, ttm: float, strike, vol, is_call, steps: int = STEPS):
    """American and European prices of each quote of one expiry on one
    Leisen-Reimer tree (strike, vol, is_call arrays of one length). Returns
    (american, european)."""
    from . import _kernels

    return _kernels.trees(*_drift(carry, ttm), np.asarray(strike, dtype=float), np.asarray(vol, dtype=float),
                          np.asarray(is_call, dtype=bool), _later_dividends(carry, ttm, steps))


def _drift(carry: Carry, ttm: float) -> Tuple[float, float, float, float]:
    """The escrowed spot, the rate, the yield and the time of the tree."""
    return float(carry.spot - carry.dividends_pv(ttm)), float(carry.rate), float(carry.dividend_yield), float(ttm)


def _later_dividends(carry: Carry, ttm: float, steps: int) -> np.ndarray:
    """At each step, the present value of the dividends still to come. The
    number of steps is made odd."""
    steps += steps % 2 == 0
    return carry.dividends_pv_at(ttm, np.arange(steps) * (ttm / steps))


@dataclass(frozen=True)
class Deamericanized:
    price_european: np.ndarray
    early_exercise_premium: np.ndarray
    implied_vol: np.ndarray
    converged: np.ndarray


def deamericanize(mid, strike, is_call, carry: Carry, ttm: float, steps: int = STEPS) -> Deamericanized:
    """The European-equivalent price and implied vol of American mids of one
    expiry, by the fixed point described in the module docstring."""
    from . import _kernels

    mid = np.asarray(mid, dtype=float)
    premium, vol, converged = _kernels.deamericanize(
        mid, np.asarray(strike, dtype=float), np.asarray(is_call, dtype=bool), float(carry.forward(ttm)),
        carry.discount(ttm), *_drift(carry, ttm), _later_dividends(carry, ttm, steps), TOLERANCE, MAX_ITERATIONS)
    return Deamericanized(price_european=mid - premium, early_exercise_premium=premium, implied_vol=vol,
                          converged=converged)
