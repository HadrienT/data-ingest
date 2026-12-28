"""Which strikes can be listed at all: the check of a chain's strikes (#124).

On 2024-07-09, 4,088 `^SPX` rows of the option chain history had strikes such
as 180.80 or 1,265,091.25, and 2,717 of them passed the recommended filter of
docs/sources.md. A strike is a term of the contract, not a price: one that
the exchange cannot list says that the row is corrupt, whatever its quote.

Two rules:

- **Every option.** The OSI symbol writes the strike on eight digits, five
  for the dollars and three for the decimals: a strike is a positive multiple
  of 0.001 under 100,000.
- **The index options, by root** (`GRIDS`), whose strikes no corporate action
  ever moves: multiples of 5 for SPX, SPXW, SPXO and OptionsDX's ambiguous
  `SPX/SPXW`, of 0.50 for XSP. The roots are named, not matched by prefix:
  SPXC is a stock and SPXL an ETF.

An ETF or a stock has the first rule only. Its listing grid is no bound on its
strikes: an adjustment (split, special dividend) moves them off it, and the
adjusted contracts are real. `scripts/check_strike_grid.py` counts theirs that
are not multiples of 0.50, so that a rule can be measured before it is written.

What this cannot see: a corrupt strike that falls on the grid. A session with
many strikes off it is to be reloaded, not only filtered.

Nor is it proof of a corrupt file: the 38 rows of 2023-08-16 are in two vendors'
files alike (docs/sources.md, "Impossible strikes").

Sources. SPX: an interval of no less than $5.00 is the general rule for index
options (SEC release 34-104390, 3 December 2025, p. 2), and every ^SPX session
stored from 2010-01-04 to 2026-12-18 but the two of #124 obeys it (23.8 M
quotes). XSP: "the lowest strike price interval Cboe may list is $0.50" for
its weeklies, $1 or more for the others (Cboe, XSP options product
specification, read on 2026-12-26).
"""

from __future__ import annotations

from typing import Optional

import numpy as np

#: The grid of each index option root.
GRIDS = {"SPX": 5.0, "SPXW": 5.0, "SPXO": 5.0, "SPX/SPXW": 5.0, "XSP": 0.5}
#: OSI symbology: the decimals of a strike, and the first one it cannot write.
OSI_GRID = 0.001
OSI_LIMIT = 100_000.0
#: Tolerance on a strike stored as a float.
TOLERANCE = 1e-6


def grid(root: str) -> Optional[float]:
    """The grid of `root`'s strikes, None where only the OSI rule applies."""
    return GRIDS.get(root)


def off_grid(root: str, strike) -> np.ndarray:
    """Which of `root`'s strikes cannot be a listed contract's."""
    strike = np.asarray(strike, dtype=float)
    step = grid(root) or OSI_GRID
    with np.errstate(invalid="ignore"):
        listed = (strike > 0) & (strike < OSI_LIMIT) & (np.abs(strike - np.round(strike / step) * step) <= TOLERANCE)
    return ~listed


def off_grid_rows(chain) -> np.ndarray:
    """`off_grid` of every row of a chain, a frame with `root` and `strike`."""
    out = np.zeros(len(chain), dtype=bool)
    roots = chain["root"].to_numpy()
    strike = chain["strike"].to_numpy(dtype=float)
    for root in set(roots):
        rows = roots == root
        out[rows] = off_grid(root, strike[rows])
    return out
