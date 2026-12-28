"""Named accounting items, read from the XBRL facts of `sec-fundamentals`.

`fundamentals.sec_facts` stores each concept under its XBRL name and leaves
the choice of tag to the consumer. The value, profitability and quality
signals (quant-backtest B12) need that choice made once, the same way for
every company, and written down: this source makes it. It reads
`fundamentals.sec_facts` and writes `fundamentals.items`, one row per
(company, item, period, filing).

**Point in time.** An item is computed inside one filing, from the facts of
that filing (same accession), for one period (same `period_end` and
`duration_days`): a value is known from its `filed` date, never earlier.
A 10-K repeats and sometimes restates the previous year: each filing gives
its own row, so a backtest reads, on day `d`, the latest row with
`filed <= d` for the period it wants. Amendments (10-K/A, 10-Q/A) are
filings like the others. `fiscal_year` and `fiscal_period` are those of the
filing, as EDGAR gives them, not of the figure: the prior-year column of a
10-K carries the 10-K's year. Read the period from `period_end` and
`duration_days`.

**Periods.** Balance-sheet items are instants (`duration_days` 0). Flow items
keep the durations the filings report: a quarter (~91 days), a year to date
(~182, ~273) or a fiscal year (~364). Nothing is derived: a fourth quarter is
not reported as such, and a consumer that wants it subtracts the nine months
from the year. Only facts in USD are read, except for `shares_outstanding`
(in shares, below).

**The mapping.** For each item, the tags are tried in the order below and the
first one present in the filing for that period gives the value; `concept`
says which one (or which formula) did. When none is present, there is **no
row**: a missing figure is never written as a zero. A zero is stored only when
the filing itself tagged a zero.

Balance sheet (instants):

- `total_assets`: `Assets`, else `LiabilitiesAndStockholdersEquity` (equal by
  the balance-sheet identity).
- `stockholders_equity` (Compustat SEQ, the parent's equity, preferred
  included): `StockholdersEquity`; else
  `StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest -
  MinorityInterest` (both needed); else `Assets - Liabilities` (both needed;
  it counts temporary equity, redeemable noncontrolling interests included,
  as equity).
- `deferred_taxes` (Compustat TXDITC, the balance-sheet deferred taxes and
  investment tax credit): `DeferredIncomeTaxLiabilitiesNet`, else
  `DeferredTaxLiabilitiesNoncurrent`; plus
  `AccumulatedDeferredInvestmentTaxCredit` when tagged (utilities). The
  gross `DeferredTaxLiabilities` of the tax footnote is not read: it is
  before the offset of deferred tax assets.
- `preferred_stock`, in Fama and French's order of preference: the
  redemption value `PreferredStockRedemptionAmount`, else the liquidating
  value `PreferredStockLiquidationPreferenceValue`, else the carrying (par)
  value `PreferredStockValue`, else `PreferredStockValueOutstanding`.
- `book_equity`, as Fama and French (1993) and Davis, Fama and French (2000)
  define it: `stockholders_equity + deferred_taxes - preferred_stock`. It
  needs `stockholders_equity`; the two other terms are added "if available",
  as in French's own construction, so a filing that tags neither gives
  `book_equity = stockholders_equity` (and `concept` lists only the terms
  used). Some studies leave deferred taxes out after 1993 (FAS 109): the
  components are stored as their own items for that reason.

Income statement and cash flows (durations):

- `revenue` (Compustat REVT): `Revenues`, else
  `RevenueFromContractWithCustomerExcludingAssessedTax` (ASC 606, from
  2018), else `SalesRevenueNet` (its name before), else
  `RevenueFromContractWithCustomerIncludingAssessedTax`, else
  `SalesRevenueGoodsNet + SalesRevenueServicesNet` (what is tagged of the
  two; before 2018, for companies that split their sales), else
  `RevenuesNetOfInterestExpense` (banks and brokers). A few filings put the
  first tag on a part of the revenue (a segment, the parent alone, related
  parties) and a later one on the total: the later one is read where the
  filing's own statement shows it (`_stated_revenue`, #160).
- `cost_of_goods_sold` (Compustat COGS): `CostOfRevenue` (the total, of
  which `CostOfGoodsAndServicesSold` is usually a part), else
  `CostOfGoodsAndServicesSold`, else `CostOfGoodsSold + CostOfServices`
  (what is tagged of the two, their names before 2018), else
  `CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization`; else,
  for a fiscal year of a 10-K that tags its cost only by product, service or
  line of business, the sum of `fundamentals.sec_split_costs`
  (`sec-split-costs`), which holds only sums the filing's own income
  statement proves. `concept` then names the parts, as in
  `CostOfGoodsAndServicesSold[srt:ProductOrServiceAxis: ProductMember +
  ServiceMember]`. That sum also replaces a tagged total that the statement
  proves to be a part of the cost (American Tower, Crown Castle, Regeneron).
  Where the statement shows other costs of what is sold and the whole cannot
  be proved, the tag is not read and there is no row (`PARTIAL_COSTS`, 30
  companies, #148, #156), unless the filing tags its own `GrossProfit`
  and the two make up its revenue. Eight
  companies tagged the lines of their cost apart, most in their older filings
  only: their lines are added up, or there is no row (`COMPANY_COSTS`, #156).
- `gross_profit` (Novy-Marx 2013: revenue minus cost of goods sold):
  `GrossProfit`, else `revenue - cost_of_goods_sold` as mapped above (both
  needed, from the same filing and period).
- `net_income` (attributable to the parent, Compustat NI): `NetIncomeLoss`,
  else `NetIncomeLossAvailableToCommonStockholdersBasic` (after preferred
  dividends), else `ProfitLoss` (noncontrolling interests included).
- `dividends` (common dividends paid, Compustat DVC):
  `PaymentsOfDividendsCommonStock`, else `PaymentsOfDividends` (preferred and
  noncontrolling dividends may be in it), else `DividendsCommonStockCash`,
  else `DividendsCommonStock` (declared, from the equity statement). A
  company that pays none usually tags nothing: no row, not a zero.

Debt (instants):

- `debt_current` (Compustat DLC): `DebtCurrent`; else the current
  maturities (`LongTermDebtCurrent`, else
  `LongTermDebtAndCapitalLeaseObligationsCurrent`) plus the short-term
  borrowings (`ShortTermBorrowings`, else `CommercialPaper`, which the former
  usually includes), whichever of the two is tagged.
- `debt_long_term` (Compustat DLTT): `LongTermDebtNoncurrent`, else
  `LongTermDebtAndCapitalLeaseObligations`, else `LongTermDebt -
  LongTermDebtCurrent` (`LongTermDebt` includes the current maturities;
  both needed).
- `debt_total` (DLTT + DLC): `debt_long_term + debt_current`, a missing
  term counting as zero, which needs at least one of them; else
  `DebtLongtermAndShorttermCombinedAmount` (often a footnote figure, which
  may include other items). Operating leases are not debt here.

Shares (an instant, in shares):

- `shares_outstanding` (common shares outstanding, for market equity):
  `dei:EntityCommonStockSharesOutstanding`, the count on the cover page,
  else `us-gaap:CommonStockSharesOutstanding`, the count on the balance
  sheet. Unlike the other items, the fallback is chosen per filing, not per
  period: the cover-page count is dated a few weeks after the balance sheet,
  so the two never share a `period_end`. One row per filing: the latest
  `period_end` of the first tag the filing has (a few filings also tag the
  cover-page count at the period end; the later date is the cover page's).
  `period_end` is the date of the count, `filed` the date it is known from.
  SEC rules (SAB Topic 4C) have a split made before a filing is issued
  reflected in its share counts, so a consumer adjusts for the splits from
  `filed` on: a split on the filing day counts, one before it does not.
  Several share classes: `sec_facts` holds only the facts without a
  dimension (below), and a fact without a class dimension is, by XBRL's
  convention, the total over the classes: the classes summed, as Fama and
  French sum them. A company that tags its counts only per class (Alphabet
  and Meta on the cover page) has no `dei` fact: the balance-sheet total is
  then used, or there is no row. The data cannot tell a class tagged
  without its dimension (a filer's error) from the total.
  A count of zero (some 90 facts) or dated after its filing (some 25: a typo
  of the year) is a tagging error, not a figure: it is not read, and the
  next count is used. This is the one item where a tagged zero is dropped:
  a listed company has shares, and a zero would give a zero market equity.

What can be wrong:

- **A tag means what the company made it mean.** `Revenues` is the total for
  most companies but has been used for one line of a multi-line revenue;
  `CostOfRevenue` may include depreciation for one firm and not another.
  The preference order picks the usual meaning, it does not check it.
- **The universe is `sec-fundamentals`'**: every S&P 500 member since XBRL
  began, once its `--full` has fetched the past ones. Join a member of a past
  day on the `cik` of its stay (`prices.sp500_ciks`), not on `tickers`: a
  symbol two companies had is only on the latest. `fundamentals.item_coverage`
  measures the universe; docs/fundamentals-items.md has the measured shares.
- **Banks have no cost of goods sold** and often no `Revenues`: their gross
  profit is missing, which is right, not a gap to fill. So do utilities,
  REITs, railroads, airlines and others that report expenses by nature: 65
  of the 426 non-financial members of 2026-12-19. 307 (72 %) have an annual
  gross profit from tagged totals, about 80 % with the split costs that are
  verified (#92). Deriving it from the total expenses was tried and rejected
  (docs/fundamentals-items.md, #90).
- **A component missing from one filing** makes `book_equity` treat it as
  zero (deferred taxes, preferred stock) and `debt_total` likewise; the
  other items have no row. Compare `concept` across a company's filings to
  see a change of tag.
- **Only non-dimensional facts** reach `sec_facts` (EDGAR's company facts
  API): a figure a company tags only on a segment or class axis is absent.
  This is why some companies with several share classes (Meta, Airbnb,
  Lennar...) have no `shares_outstanding` at all.
- **Share counts in the wrong scale.** Where a filing tags both counts,
  96 % agree within 5 %; about 0.5 % differ by a factor near 1,000 (one
  of them tagged in thousands), either way. Nothing corrects it: a consumer
  that sees a count jump a thousandfold between filings should distrust it.

Runs: a routine run computes every filing with a fact filed in the
lookback, and every filing of `sec_facts` that has no item yet (the first
run, a company `sec-fundamentals` backfilled) or whose split cost has been
verified since. `--full` recomputes them all:
the command after a change of mapping, or after `sec-fundamentals --full`
added concepts to filings already computed. Rows are replaced per filing
(snapshot on `cik, accession`), so an item a new mapping no longer produces
disappears with the recompute. A filing whose facts give no item at all (a
handful) is due again on every run, which costs nothing worth avoiding.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
from psycopg import sql

from .sec_split_costs import COST_TAGS
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.fundamentals_items")

#: The columns of `fundamentals.sec_facts` the computation reads.
FACT_COLUMNS = ["cik", "tickers", "concept", "unit", "period_start", "period_end", "duration_days",
                "value", "fiscal_year", "fiscal_period", "form", "filed", "accession"]

#: Companies computed per frame on a full run: a few hundred thousand facts.
CIKS_PER_FRAME = 50


@dataclass(frozen=True)
class Rule:
    """One way of getting an item: the tags it adds and subtracts. Every tag
    in `plus` and `minus` must be present, except those in `optional`, which
    count as zero when absent. Those in `requires` must be present too, and are
    not added. `concept` names the tags actually used."""

    plus: Tuple[str, ...]
    minus: Tuple[str, ...] = ()
    optional: Tuple[str, ...] = ()
    requires: Tuple[str, ...] = ()


def tag(name: str) -> Rule:
    return Rule((name,))


def diff(a: str, b: str) -> Rule:
    return Rule((a,), (b,))


#: Not an XBRL tag: the verified sum of `fundamentals.sec_split_costs`, read
#: where the filing has no total, or tags a part as if it were the total.
#: `concept` gets the formula of the sum.
SPLIT_COST = "SplitCostOfRevenue"
SPLIT_COLUMNS = ["cik", "accession", "period_end", "duration_days", "value", "formula"]


#: Companies whose tagged cost is one cost among several of what they sell, and
#: the first period end concerned (None: all). Not read, unless the filing tags
#: its own GrossProfit and the two make up its revenue. The line left out is
#: named; it was found in the company facts or the 10-Ks of every year concerned
#: (docs/fundamentals-items.md, #148).
PARTIAL_COSTS: Dict[int, Optional[date]] = {
    4904: None,  # American Electric Power: operations and maintenance
    1130310: None,  # CenterPoint: operations and maintenance, gas purchased
    1326160: None,  # Duke: operations and maintenance
    352541: None,  # Alliant: fuel, other operating costs
    1111711: None,  # NiSource: operations and maintenance
    788784: None,  # PSEG: operations and maintenance
    764622: None,  # Pinnacle West: operations and maintenance
    783325: None,  # WEC: other operation and maintenance
    64803: None,  # CVS: medical claims
    1506307: None,  # Kinder Morgan: operations and maintenance
    107263: None,  # Williams: operating and maintenance costs
    93410: None,  # Chevron: operating expenses
    33213: None,  # EQT: production
    1041061: date(2018, 1, 1),  # Yum: franchise advertising, gross since ASC 606
    46080: None,  # Hasbro: royalties
    40545: None,  # General Electric: insurance losses
    1543151: None,  # Uber: operations and support
    1559720: None,  # Airbnb: operations and support
    # Past members (#156).
    1054833: None,  # Coventry: medical claims
    1279363: None,  # WellCare: medical claims
    1066107: None,  # El Paso: operation and maintenance
    1004155: None,  # AGL Resources: operation and maintenance
    916863: None,  # Integrys: operation and maintenance
    72207: None,  # Noble Energy: lease operating expense
    717423: None,  # Murphy Oil: lease operating expense
    315852: None,  # Range Resources: lease operating expense, transportation
    1361658: None,  # Wyndham Destinations: operating expenses
    1301063: None,  # Alpha Natural Resources: freight and handling, cost of other revenues
    96223: date(2013, 1, 1),  # Leucadia: compensation of Jefferies, bought in 2013
    101830: date(2018, 1, 1),  # Sprint: equipment (see also `COMPANY_COSTS`)
}


#: Companies that tagged each line of their cost of revenue apart, where the
#: order of `DURATION_ITEMS` reads one line only: the last period end concerned
#: (None: all), and the rules that replace it until then. No rule applies: no row,
#: not one line.
#: Checked against the other lines of the statement (docs/fundamentals-items.md, #156).
COMPANY_COSTS: Dict[int, Tuple[Optional[date], Sequence[Rule]]] = {
    # C.H. Robinson: products sold, and purchased transportation (nine times
    # larger), a tag of its own that the company facts leave out. They are all
    # its costs but two, the personnel and the other overheads. Only where the
    # products are tagged: of its later filings that repeat these periods, two
    # 10-Qs tag as `Revenues` the revenue net of the transportation. Their
    # revenue is corrected since #160, so a cost could be derived there: not done.
    # The others have no row either.
    1043277: (date(2018, 3, 31), (
        Rule(("CostsAndExpenses",), ("LaborAndRelatedExpense", "OtherSellingGeneralAndAdministrativeExpense"),
             requires=("CostOfGoodsSold",)),
        Rule(("CostsAndExpenses",), ("LaborAndRelatedExpense", "SellingGeneralAndAdministrativeExpense"),
             requires=("CostOfGoodsSold",)),
    )),
    # Cadence: products, services, maintenance.
    813672: (date(2012, 12, 29), (
        Rule(("CostOfGoodsSold", "TechnologyServicesCosts", "CostOfServicesMaintenanceCosts")),
    )),
    # IQVIA (Quintiles): services, and the expenses its clients reimburse, which
    # are in its revenue. `CostOfRevenue` (2013) and the last tag (from 2019) are totals.
    1478242: (date(2017, 12, 31), (
        Rule(("CostOfServices", "CostOfReimbursableExpense")),
        tag("CostOfRevenue"),
        tag("CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization"),
    )),
    # SBA: towers and site development. Its `CostOfRevenue` is 0.2 million then;
    # later it is the total, and `CostOfGoodsAndServicesSold` a part.
    1034054: (date(2012, 12, 31), (
        tag("CostOfGoodsAndServicesSold"),
        Rule(("CostOfServices", "DirectCostsOfLeasedAndRentedPropertyOrEquipment")),
    )),
    # DISH: subscribers, satellites and transmission, equipment and other. From
    # November 2020 the first two are one tag; the filings from November 2018
    # to August 2020 do not tag the subscribers' (eight times the satellites'), so no row.
    1001082: (None, (
        Rule(("CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization",
              "OtherCostOfOperatingRevenue")),
        Rule(("CostOfGoodsAndServicesSold", "CostOfGoodsSoldSubscription", "OtherCostOfOperatingRevenue")),
    )),
    # International Game Technology: products, gaming operations, interactive.
    353944: (None, (
        Rule(("CostOfGoodsSold", "OtherCostOfServices", "CostOfServicesLicensesAndServices")),
        Rule(("CostOfGoodsSold", "CostOfServices", "CostOfServicesLicensesAndServices")),
        Rule(("CostOfGoodsSold", "CostOfServices")),
    )),
    # Sprint: equipment and services. From the 10-K of fiscal 2017 on, only the
    # services are tagged, for the earlier years it repeats too.
    101830: (date(2017, 12, 31), (
        tag("CostOfGoodsAndServicesSold"),
        Rule(("CostOfGoodsSold", "CostOfServices")),
    )),
    # Frontier: the network access costs only, until its reorganisation of April 2021.
    # The 10-K for 2022 has the whole for 2020 again: given up, a rule knows the period only.
    20520: (date(2021, 3, 31), ()),
}


#: Companies whose `Revenues` is known to be a part of the revenue where a larger
#: revenue is tagged, though their filings do not all prove it: the first period
#: end concerned (None: all), whether that larger one is the total, and whether
#: the first tag is read where it is alone. Else, no row.
#: (docs/fundamentals-items.md, #160)
COMPANY_REVENUES: Dict[int, Tuple[Optional[date], bool, bool]] = {
    1166126: (None, True, True),  # J.C. Penney: the net sales, without the credit income, from 2018
    1389170: (None, True, True),  # Targa: the sales of commodities, without the fees, in the filings of 2018 and 2019
    109380: (date(2018, 1, 1), True, False),  # Zions: the fees, without the interest; alone from November 2024
    40545: (None, False, True),  # General Electric: neither is the total, in the quarters of some 10-Ks
}


#: Items computed from tags only, each rule in order of preference (see the
#: module docstring). The items built from other items (book_equity,
#: gross_profit, debt_total, debt_current's parts) are in `compute_items`.
INSTANT_ITEMS: Dict[str, Sequence[Rule]] = {
    "total_assets": (tag("Assets"), tag("LiabilitiesAndStockholdersEquity")),
    "stockholders_equity": (
        tag("StockholdersEquity"),
        diff("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "MinorityInterest"),
        diff("Assets", "Liabilities"),
    ),
    "deferred_taxes": (
        Rule(("DeferredIncomeTaxLiabilitiesNet", "AccumulatedDeferredInvestmentTaxCredit"),
             optional=("AccumulatedDeferredInvestmentTaxCredit",)),
        Rule(("DeferredTaxLiabilitiesNoncurrent", "AccumulatedDeferredInvestmentTaxCredit"),
             optional=("AccumulatedDeferredInvestmentTaxCredit",)),
        tag("AccumulatedDeferredInvestmentTaxCredit"),
    ),
    "preferred_stock": (
        tag("PreferredStockRedemptionAmount"),
        tag("PreferredStockLiquidationPreferenceValue"),
        tag("PreferredStockValue"),
        tag("PreferredStockValueOutstanding"),
    ),
    "debt_current": (tag("DebtCurrent"),),  # else DEBT_CURRENT_PARTS
    "debt_long_term": (
        tag("LongTermDebtNoncurrent"),
        tag("LongTermDebtAndCapitalLeaseObligations"),
        diff("LongTermDebt", "LongTermDebtCurrent"),
    ),
}

#: The parts of `debt_current` added when `DebtCurrent` is not tagged.
DEBT_CURRENT_PARTS: Tuple[Sequence[Rule], ...] = (
    (tag("LongTermDebtCurrent"), tag("LongTermDebtAndCapitalLeaseObligationsCurrent")),
    (tag("ShortTermBorrowings"), tag("CommercialPaper")),
)

DURATION_ITEMS: Dict[str, Sequence[Rule]] = {
    "revenue": (
        tag("Revenues"),
        tag("RevenueFromContractWithCustomerExcludingAssessedTax"),
        tag("SalesRevenueNet"),
        tag("RevenueFromContractWithCustomerIncludingAssessedTax"),
        Rule(("SalesRevenueGoodsNet", "SalesRevenueServicesNet"),
             optional=("SalesRevenueGoodsNet", "SalesRevenueServicesNet")),
        tag("RevenuesNetOfInterestExpense"),
    ),
    "cost_of_goods_sold": (
        tag(SPLIT_COST),  # only where there is no total, or one proved to be a part
        tag("CostOfRevenue"),
        tag("CostOfGoodsAndServicesSold"),
        Rule(("CostOfGoodsSold", "CostOfServices"), optional=("CostOfGoodsSold", "CostOfServices")),
        tag("CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization"),
    ),
    "net_income": (
        tag("NetIncomeLoss"),
        tag("NetIncomeLossAvailableToCommonStockholdersBasic"),
        tag("ProfitLoss"),
    ),
    "dividends": (
        tag("PaymentsOfDividendsCommonStock"),
        tag("PaymentsOfDividends"),
        tag("DividendsCommonStockCash"),
        tag("DividendsCommonStock"),
    ),
}

#: `shares_outstanding`'s tags in order of preference, read in `SHARES_UNIT`
#: (the cover page's `dei` count, then the balance sheet's).
SHARES_CONCEPTS: Tuple[str, ...] = ("EntityCommonStockSharesOutstanding", "CommonStockSharesOutstanding")
SHARES_UNIT = "shares"

ITEMS: Tuple[str, ...] = (
    "total_assets", "stockholders_equity", "deferred_taxes", "preferred_stock", "book_equity",
    "revenue", "cost_of_goods_sold", "gross_profit", "net_income", "dividends",
    "debt_current", "debt_long_term", "debt_total", "shares_outstanding",
)


def usd_concepts_read() -> List[str]:
    """The XBRL concepts the mapping reads in USD."""
    names = {"GrossProfit", "CostsAndExpenses", "OperatingIncomeLoss", "DebtLongtermAndShorttermCombinedAmount"}
    for rules in (*INSTANT_ITEMS.values(), *DEBT_CURRENT_PARTS, *DURATION_ITEMS.values(),
                  *(rules for _, rules in COMPANY_COSTS.values())):
        for rule in rules:
            names.update(rule.plus)
            names.update(rule.minus)
    return sorted(names - {SPLIT_COST})


def concepts_read() -> List[str]:
    """Every XBRL concept the mapping reads (sec-fundamentals must store them)."""
    return sorted({*usd_concepts_read(), *SHARES_CONCEPTS})


_GROUP = ["cik", "accession", "period_end", "duration_days"]
_META = ["tickers", "period_start", "form", "fiscal_year", "fiscal_period", "filed"]


def _label(so_far: pd.Series, present: pd.Series, name, sign: float) -> np.ndarray:
    """The text a term adds to a formula: "A", " + A", " - A" or "-A"."""
    first = so_far == ""
    prefix = np.where(first, "" if sign > 0 else "-", " + " if sign > 0 else " - ")
    return np.where(present, prefix + (name if isinstance(name, str) else name.to_numpy()), "")


def _apply(wide: pd.DataFrame, rule: Rule) -> Tuple[pd.Series, pd.Series]:
    """(value, concept) of one rule on every row; NaN where it does not apply."""
    terms = [(c, 1.0) for c in rule.plus] + [(c, -1.0) for c in rule.minus]
    value = pd.Series(0.0, index=wide.index)
    applies = pd.Series(True, index=wide.index)
    for concept in rule.requires:
        applies &= wide[concept].notna() if concept in wide.columns else False
    used = pd.Series("", index=wide.index, dtype=object)
    any_present = pd.Series(False, index=wide.index)
    for concept, sign in terms:
        column = wide[concept] if concept in wide.columns else pd.Series(np.nan, index=wide.index)
        present = column.notna()
        if concept not in rule.optional:
            applies &= present
        any_present |= present
        value = value + sign * column.fillna(0.0)
        used = used + _label(used, present, concept, sign)
    applies &= any_present
    return value.where(applies), used.where(applies)


def _coalesce(wide: pd.DataFrame, rules: Sequence[Rule]) -> Tuple[pd.Series, pd.Series]:
    """The first rule that applies, row by row."""
    value = pd.Series(np.nan, index=wide.index)
    concept = pd.Series(None, index=wide.index, dtype=object)
    for rule in rules:
        v, c = _apply(wide, rule)
        fill = value.isna() & v.notna()
        value = value.where(~fill, v)
        concept = concept.where(~fill, c)
    return value, concept


def _sum_items(parts: Sequence[Tuple[pd.Series, pd.Series, int]]) -> Tuple[pd.Series, pd.Series]:
    """The sign-weighted sum of (value, concept, sign) parts, missing parts as zero;
    NaN where every part is missing."""
    index = parts[0][0].index
    value = pd.Series(0.0, index=index)
    any_present = pd.Series(False, index=index)
    concept = pd.Series("", index=index, dtype=object)
    for v, c, sign in parts:
        present = v.notna()
        any_present |= present
        value = value + sign * v.fillna(0.0)
        concept = concept + _label(concept, present, c.fillna("").astype(str), sign)
    return value.where(any_present), concept.where(any_present)


def compute_items(facts: pd.DataFrame, splits: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """The items (in `FundamentalsItems.table` column order) of the facts given,
    which must hold every fact of each filing they touch. `splits`: the
    verified split costs of these filings (`SPLIT_COLUMNS`)."""
    columns = FundamentalsItems.table.column_names
    frames = _usd_items(facts[(facts["unit"] == "USD") & facts["concept"].isin(usd_concepts_read())], splits)
    shares = _shares_outstanding(facts[(facts["unit"] == SHARES_UNIT) & facts["concept"].isin(SHARES_CONCEPTS)])
    if not shares.empty:
        frames.append(shares)
    if not frames:
        return pd.DataFrame(columns=columns)
    out = pd.concat(frames, ignore_index=True)
    out.loc[out["duration_days"] == 0, "period_start"] = None
    out["fiscal_year"] = out["fiscal_year"].astype("Int64")
    order = {item: i for i, item in enumerate(ITEMS)}
    out = out.sort_values("item", key=lambda s: s.map(order), kind="stable")
    return out[columns].reset_index(drop=True)


def _shares_outstanding(facts: pd.DataFrame) -> pd.DataFrame:
    """One `shares_outstanding` row per filing: the latest count of the
    first of `SHARES_CONCEPTS` the filing tags (see the module docstring).
    A count of zero, or dated after its filing, is a tagging error: not read."""
    facts = facts[(facts["value"] > 0) & (pd.to_datetime(facts["period_end"]) <= pd.to_datetime(facts["filed"]))]
    if facts.empty:
        return facts
    rank = facts["concept"].map({c: i for i, c in enumerate(SHARES_CONCEPTS)})
    chosen = (facts.assign(_rank=rank)
              .sort_values(["cik", "accession", "_rank", "period_end"], ascending=[True, True, True, False])
              .drop_duplicates(["cik", "accession"], keep="first")
              .drop(columns="_rank"))
    out = chosen.copy()
    out["item"] = "shares_outstanding"
    out["duration_days"] = 0
    return out


#: Share of the revenue by which cost and gross profit may miss it.
WHOLE_COST_TOLERANCE = 0.01


def _partial_cost(wide: pd.DataFrame) -> np.ndarray:
    """The rows whose tagged cost is not read (`PARTIAL_COSTS`): those where it
    does not make up the revenue with the gross profit the filing tags."""
    ends = pd.to_datetime(wide.index.get_level_values("period_end"))
    partial = np.zeros(len(wide), dtype=bool)
    for cik, since in PARTIAL_COSTS.items():
        of = wide.index.get_level_values("cik") == cik
        partial |= of if since is None else of & (ends >= pd.Timestamp(since))
    if "GrossProfit" not in wide.columns or not partial.any():
        return partial
    revenue, _ = _coalesce(wide, DURATION_ITEMS["revenue"])
    cost, _ = _coalesce(wide, [rule for rule in DURATION_ITEMS["cost_of_goods_sold"] if rule.plus != (SPLIT_COST,)])
    whole = (cost + wide["GrossProfit"] - revenue).abs() <= WHOLE_COST_TOLERANCE * revenue.abs()
    return partial & ~whole.to_numpy()


def _company_costs(wide: pd.DataFrame, value: pd.Series, concept: pd.Series) -> Tuple[pd.Series, pd.Series]:
    """The cost of revenue, with the rules of `COMPANY_COSTS` where they hold."""
    ciks = wide.index.get_level_values("cik")
    ends = pd.to_datetime(wide.index.get_level_values("period_end"))
    for cik, (until, rules) in COMPANY_COSTS.items():
        concerned = (ciks == cik) & (until is None or ends <= pd.Timestamp(until))
        if concerned.any():
            v, c = _coalesce(wide, (tag(SPLIT_COST), *rules))
            value, concept = value.where(~concerned, v), concept.where(~concerned, c)
    return value, concept


#: A revenue is the total of a statement within this share of it (rounding, a small line left out).
STATEMENT_TOLERANCE = 0.01
#: Closer than this, the first tag is the total: a small gain in the operating
#: income can make a later tag match better (Coterra, 2024).
EXACT_TOLERANCE = 0.001


def _stated_revenue(wide: pd.DataFrame, value: pd.Series, concept: pd.Series) -> Tuple[pd.Series, pd.Series]:
    """The revenue, where the filing shows that the first tag is only a part of
    it and that a later one is the total (#160): the later one is closer to the
    costs plus the operating income, or to a cost of revenue plus the gross
    profit, and equal to it within the tolerance, where the first is not exact; or the first is below a cost,
    an operating income or a net income the later covers, and below half of it
    (a loss can put the revenue just under its cost). The companies of
    `COMPANY_REVENUES` need no such proof. The value is never replaced by a
    smaller one, nor by one that is not tagged."""
    def read(name: str) -> pd.Series:
        return wide[name] if name in wide.columns else pd.Series(np.nan, index=wide.index)

    totals = [read("CostsAndExpenses") + read("OperatingIncomeLoss")]
    totals += [read(cost) + read("GrossProfit") for cost in COST_TAGS]
    floor = pd.concat([read(c) for c in (*COST_TAGS, "OperatingIncomeLoss", "NetIncomeLoss")], axis=1).max(axis=1)

    def distance(v: pd.Series) -> pd.Series:
        """To the closest total of the statement, as a share of it."""
        return pd.concat([(v - t).abs() / t.where(t > 0) for t in totals], axis=1).min(axis=1)

    first, from_first = value, distance(value).fillna(np.inf)
    candidates = [_apply(wide, rule) for rule in DURATION_ITEMS["revenue"]]
    largest = pd.concat([v for v, _ in candidates], axis=1).max(axis=1)
    ciks = wide.index.get_level_values("cik")
    ends = pd.to_datetime(wide.index.get_level_values("period_end"))
    listed = pd.Series(False, index=wide.index)
    for cik, (since, _, _) in COMPANY_REVENUES.items():
        listed |= (ciks == cik) & (since is None or ends >= pd.Timestamp(since))

    done = value.isna()
    for shown in (
        lambda v: listed & (v == largest),
        lambda v: ~listed & (from_first > EXACT_TOLERANCE)
        & (distance(v) <= STATEMENT_TOLERANCE) & (distance(v) < from_first),
        lambda v: ~listed & (from_first > STATEMENT_TOLERANCE) & (first < floor) & (v >= floor) & (first < v / 2),
    ):
        for v, c in candidates:
            take = ~done & (v > first.clip(lower=0)) & shown(v)
            value, concept, done = value.where(~take, v), concept.where(~take, c), done | take
    for cik, (_, larger, alone) in COMPANY_REVENUES.items():
        read_wrongly = done if not larger else pd.Series(False, index=wide.index)
        read_wrongly = read_wrongly | (~done if not alone else False)
        dropped = listed & (ciks == cik) & read_wrongly
        value, concept = value.where(~dropped), concept.where(~dropped, None)
    return value, concept


def _usd_items(facts: pd.DataFrame, splits: Optional[pd.DataFrame] = None) -> List[pd.DataFrame]:
    """The items read in USD, one frame per item (none when no row)."""
    if facts.empty:
        return []
    meta = facts.groupby(_GROUP, sort=False)[_META].first()
    wide = facts.pivot_table(index=_GROUP, columns="concept", values="value", aggfunc="first")
    wide = wide.reindex(meta.index)
    formulas = None
    if splits is not None and not splits.empty:
        by_period = splits.set_index(_GROUP)
        wide[SPLIT_COST] = by_period["value"].astype(float).reindex(wide.index)
        formulas = by_period["formula"].reindex(wide.index)
    instant = wide.index.get_level_values("duration_days") == 0
    wide.loc[_partial_cost(wide), [c for c in COST_TAGS if c in wide.columns]] = np.nan

    results: Dict[str, Tuple[pd.Series, pd.Series]] = {}
    for item, rules in INSTANT_ITEMS.items():
        v, c = _coalesce(wide, rules)
        results[item] = (v.where(instant), c.where(instant))
    for item, rules in DURATION_ITEMS.items():
        v, c = _coalesce(wide, rules)
        if item == "revenue":
            v, c = _stated_revenue(wide, v, c)
        elif item == "cost_of_goods_sold":
            v, c = _company_costs(wide, v, c)
            if formulas is not None:
                c = c.where(c != SPLIT_COST, formulas)
        results[item] = (v.where(~instant), c.where(~instant))

    tagged_v, tagged_c = results["debt_current"]
    parts_v, parts_c = _sum_items([(*_coalesce(wide, rules), 1) for rules in DEBT_CURRENT_PARTS])
    results["debt_current"] = (tagged_v.where(tagged_v.notna(), parts_v).where(instant),
                               tagged_c.where(tagged_v.notna(), parts_c).where(instant))

    seq_v, seq_c = results["stockholders_equity"]
    dt_v, dt_c = results["deferred_taxes"]
    ps_v, ps_c = results["preferred_stock"]
    be_v, be_c = _sum_items([(seq_v, seq_c, 1), (dt_v, dt_c, 1), (ps_v, ps_c, -1)])
    results["book_equity"] = (be_v.where(seq_v.notna()), be_c.where(seq_v.notna()))

    gp_tag = wide["GrossProfit"] if "GrossProfit" in wide.columns else pd.Series(np.nan, index=wide.index)
    rev_v, rev_c = results["revenue"]
    cogs_v, cogs_c = results["cost_of_goods_sold"]
    both = rev_v.notna() & cogs_v.notna()
    several = cogs_c.str.contains(" ", regex=False, na=False)  # "revenue - (A + B)"
    cogs_c = cogs_c.where(~several, "(" + cogs_c.fillna("") + ")")
    gp_v = gp_tag.where(gp_tag.notna(), (rev_v - cogs_v).where(both))
    gp_c = pd.Series(np.where(gp_tag.notna(), "GrossProfit",
                              np.where(both, rev_c.fillna("") + " - " + cogs_c.fillna(""), None)),
                     index=wide.index, dtype=object)
    results["gross_profit"] = (gp_v.where(~instant), gp_c.where(~instant & gp_v.notna()))

    combined = wide["DebtLongtermAndShorttermCombinedAmount"] if "DebtLongtermAndShorttermCombinedAmount" in wide.columns \
        else pd.Series(np.nan, index=wide.index)
    sum_v, sum_c = _sum_items([(*results["debt_long_term"], 1), (*results["debt_current"], 1)])
    dt_total = sum_v.where(sum_v.notna(), combined).where(instant)
    dt_total_c = pd.Series(np.where(sum_v.notna(), sum_c, "DebtLongtermAndShorttermCombinedAmount"),
                           index=wide.index, dtype=object).where(dt_total.notna())
    results["debt_total"] = (dt_total, dt_total_c)

    frames = []
    base = meta.reset_index()
    for item in results:
        v, c = results[item]
        keep = v.notna().to_numpy()
        if not keep.any():
            continue
        part = base.loc[keep].copy()
        part["item"] = item
        part["value"] = v.to_numpy()[keep]
        part["concept"] = c.to_numpy()[keep]
        frames.append(part)
    return frames


class FundamentalsItems(Source):
    name = "fundamentals-items"
    description = "Named accounting items (book equity, revenue, debt...) from the SEC XBRL facts"
    write_mode = WriteMode.SNAPSHOT
    inputs = ("sec-fundamentals", "sec-split-costs")
    #: The tables it reads (schema, name), a test schema in the tests.
    facts = ("fundamentals", "sec_facts")
    split_costs = ("fundamentals", "sec_split_costs")
    lookback_days = 30

    table = TableSpec(
        schema="fundamentals",
        name="items",
        columns=(
            Column("cik", "INTEGER", nullable=False),
            Column("tickers", "TEXT", nullable=False),
            Column("item", "TEXT", nullable=False),
            Column("period_start", "DATE"),
            Column("period_end", "DATE", nullable=False),
            Column("duration_days", "INTEGER", nullable=False),
            Column("value", "DOUBLE PRECISION", nullable=False),
            Column("concept", "TEXT", nullable=False),
            Column("fiscal_year", "INTEGER"),
            Column("fiscal_period", "TEXT"),
            Column("form", "TEXT", nullable=False),
            Column("filed", "DATE", nullable=False),
            Column("accession", "TEXT", nullable=False),
        ),
        primary_key=("cik", "item", "period_end", "duration_days", "accession"),
        snapshot_key=("cik", "accession"),
        indexes=(("filed",), ("item", "period_end"), ("cik", "accession")),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        raise NotImplementedError("fundamentals-items reads the database: see frames")

    def frames(self, db, window: Window) -> Iterator[pd.DataFrame]:
        since = None if window.full else window.start
        with db.connect() as conn:
            if conn.execute("SELECT to_regclass(%s)", (".".join(self.facts),)).fetchone()[0] is None:
                logger.warning("%s: %s does not exist yet", self.name, ".".join(self.facts))
                return
            due = self._due(conn, since)
        ciks = sorted(due)
        logger.info("%s: %d filings of %d companies to compute", self.name, sum(map(len, due.values())), len(ciks))
        for i in range(0, len(ciks), CIKS_PER_FRAME):
            part = ciks[i:i + CIKS_PER_FRAME]
            with db.connect() as conn:
                accessions = sorted(a for cik in part for a in due[cik])
                facts = self._facts(conn, part, accessions)
                splits = self._splits(conn, part, accessions)
            items = compute_items(facts, splits)
            logger.info("%s: %d filings, %d items", self.name, facts["accession"].nunique(), len(items))
            yield items

    def _sql(self, table: Tuple[str, str]) -> sql.Composed:
        return sql.SQL("{}.{}").format(sql.Identifier(table[0]), sql.Identifier(table[1]))

    def _due(self, conn, since) -> Dict[int, set]:
        """{cik: accessions} to compute: every filing with a fact the mapping
        reads, or only those with one filed since `since`, those not computed
        yet, and those whose split cost was verified since."""
        facts = self._sql(self.facts)
        params: list = self._relevant_params()
        query = sql.SQL("SELECT DISTINCT cik, accession FROM {} f WHERE {}").format(facts, self._RELEVANT)
        computed = conn.execute("SELECT to_regclass(%s)", (self.table.qualified,)).fetchone()[0] is not None
        if since and computed:  # else every filing is due
            params.append(since)
            items = self._sql((self.table.schema, self.table.name))
            query += sql.SQL(
                " AND (filed >= %s OR NOT EXISTS (SELECT 1 FROM {} i WHERE i.cik = f.cik AND i.accession = f.accession)"
            ).format(items)
            if self._exists(conn, self.split_costs):
                query += sql.SQL(
                    " OR (f.cik, f.accession) IN (SELECT s.cik, s.accession FROM {} s WHERE s.status = 'verified'"
                    " AND NOT EXISTS (SELECT 1 FROM {} i WHERE i.cik = s.cik AND i.accession = s.accession"
                    " AND i.period_end = s.period_end AND i.duration_days = s.duration_days"
                    " AND i.item = 'cost_of_goods_sold'))"
                ).format(self._sql(self.split_costs), items)
            query += sql.SQL(")")
        due: Dict[int, set] = {}
        for cik, accession in conn.execute(query, params).fetchall():
            due.setdefault(cik, set()).add(accession)
        return due

    #: The facts the mapping reads: its USD concepts and its share counts.
    _RELEVANT = sql.SQL("((unit = 'USD' AND concept = ANY(%s)) OR (unit = %s AND concept = ANY(%s)))")

    @staticmethod
    def _relevant_params() -> list:
        return [usd_concepts_read(), SHARES_UNIT, list(SHARES_CONCEPTS)]

    def _facts(self, conn, ciks: List[int], accessions: List[str]) -> pd.DataFrame:
        """The facts the mapping reads, of the filings given: a filing is
        computed whole."""
        query = sql.SQL(
            "SELECT {cols} FROM {t} WHERE cik = ANY(%s) AND accession = ANY(%s) AND {relevant}"
        ).format(cols=sql.SQL(", ").join(sql.Identifier(c) for c in FACT_COLUMNS), t=self._sql(self.facts),
                 relevant=self._RELEVANT)
        rows = conn.execute(query, [ciks, accessions, *self._relevant_params()]).fetchall()
        return pd.DataFrame(rows, columns=FACT_COLUMNS)

    @staticmethod
    def _exists(conn, table: Tuple[str, str]) -> bool:
        return conn.execute("SELECT to_regclass(%s)", (".".join(table),)).fetchone()[0] is not None

    def _splits(self, conn, ciks: List[int], accessions: List[str]) -> Optional[pd.DataFrame]:
        """The verified split costs of the filings given."""
        if not self._exists(conn, self.split_costs):
            return None
        query = sql.SQL(
            "SELECT {cols} FROM {t} WHERE cik = ANY(%s) AND accession = ANY(%s) AND status = 'verified'"
        ).format(cols=sql.SQL(", ").join(sql.Identifier(c) for c in SPLIT_COLUMNS), t=self._sql(self.split_costs))
        return pd.DataFrame(conn.execute(query, [ciks, accessions]).fetchall(), columns=SPLIT_COLUMNS)
