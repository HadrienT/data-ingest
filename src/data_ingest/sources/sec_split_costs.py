"""Cost of revenue that a 10-K reports only by product, service or line of
business, added up when the filing itself proves the sum.

GE, RTX, Thermo Fisher or Verizon tag their cost of revenue on the lines of
the income statement (products, services) and give no total. EDGAR's company
facts API leaves out every fact with a dimension, so `sec-fundamentals` has
nothing for them (#92). This source reads the filing's own XBRL (`_xbrl`) and
writes `fundamentals.sec_split_costs`, one row per 10-K and fiscal year it
reports. `fundamentals-items` takes the verified ones for `cost_of_goods_sold`
when the filing has no total.

**A sum is written only when it is proved.** A filing states how its income
statement adds up, in its calculation tree: total costs = cost of revenue +
SG&A + research... Every other figure of that equation is tagged, so the
equation gives the cost of revenue without looking at its parts. A sum passes
three tests, or it is refused and `value` is NULL:

1. *It adds up.* The parts, along one axis, equal the parent less its other
   children, within the rounding of the figures. A member that overlaps
   another, or a line nobody tagged, breaks the equality.
2. *Nothing else is a cost of what is sold.* Every other line of the equation,
   up to the one that holds the revenue, is known to sit below the gross
   profit (`BELOW_GROSS_PROFIT`: SG&A, research, depreciation, restructuring,
   interest...). A utility's fuel next to its operation and maintenance, or an
   oil producer's purchases next to its lifting costs, is one cost among
   several: the arithmetic holds, the figure is not the cost of revenue. A
   line that is not in the list refuses the sum, a new one included.
3. *It is the whole statement.* The equations lead to the revenue or to the
   total of costs and expenses: a subtotal proves nothing.

Lines that are themselves costs of revenue by their XBRL definition but have
their own tag (`OTHER_COSTS_OF_REVENUE`: AT&T's other cost of revenue, the
amortization Intuit charges to it) are added to the sum, and named in it.

Some filings leave the lines with a dimension out of their tree. Two equations
are then tried, with the same exactness: the tree's operating income, with the
revenue and the cost put back (Huntington Ingalls until 2021), and total
operating expenses = cost of revenue + SG&A (+ R&D) (Northrop Grumman).

`status` says what happened:

- `verified`: `value` is the cost, `formula` its parts, `check_formula` the
  equation that proves it.
- `other_costs`: test 2 failed; `detail` names the lines.
- `not_adding_up`: test 1 failed; `detail` gives the sum and what the equation
  asks for.
- `partial_statement`: test 3 failed.
- `no_equation`: no calculation holds the cost.
- `no_split_cost`: the filing tags no cost of revenue by line (expenses by
  nature: railroads, airlines, hospitals), or has no XBRL to read.

**What can be wrong.** The costs are as the company presents them: many
exclude depreciation and amortization, shown on their own line, as Compustat's
COGS does; others include it. That is also true of the totals
`fundamentals-items` reads. The equation of the current year is applied to the
two earlier years the filing repeats; where the lines have changed since, they
do not add up and are refused.

**A tagged total can be a part.** Regeneron's 10-K for 2020 tags the cost of
its contract manufacturing without a dimension for the two earlier years;
American Tower and Crown Castle tag their services so, and their towers under
another tag. In a filing that is read, a tagged total is checked the same way:
when the statement proves a larger cost, that one is written, with the tagged
figure in `detail`, and `fundamentals-items` prefers it.

**Which filings.** The 10-Ks (and 10-K/As) of `fundamentals.sec_facts` whose
latest fiscal year has no undimensioned cost of revenue, and those of
`PARTIAL_TOTALS`: on a routine run, those filed in the window and those never
read; all of them with `--full` (one or two requests each, a few megabytes
read and not kept). Quarters are not read: the signals that use the gross
profit are annual.

**A filing EDGAR does not serve** is skipped, tried once more at the end, and
logged. It has no row, so the next routine run reads it. **A run that stopped
is resumed by a run without `--full`**, which reads only what is missing.
After `MAX_FAILURES_IN_A_ROW` filings EDGAR itself is down, and the run fails.
"""

from __future__ import annotations

import logging
import zipfile
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from itertools import product
from typing import Dict, Iterator, List, Optional, Sequence, Tuple
from xml.etree.ElementTree import ParseError

import pandas as pd
from psycopg import sql

from ._sec_common import EdgarUnavailable, SecClient
from ._xbrl import Fact, FilingXbrl, Tree, fetch_filing
from ..core.source import Source, Window
from ..core.spec import Column, TableSpec, WriteMode

logger = logging.getLogger("data_ingest.sec_split_costs")

#: A flow figure of this many days is a fiscal year (52 or 53 weeks).
ANNUAL_DAYS = (350, 380)
#: Filings per frame written: a long run keeps what it has done.
FILINGS_PER_FRAME = 100

#: Beyond this many unreadable filings in a row, EDGAR is down: the run stops.
MAX_FAILURES_IN_A_ROW = 5
#: However coarse the rounding, a sum may not be off by more than this share.
MAX_GAP = 0.002


def _us_gaap(*names: str) -> frozenset:
    return frozenset(f"us-gaap:{name}" for name in names)


#: The tags `fundamentals-items` reads a cost of revenue from: a filing with
#: one of them undimensioned needs no sum.
COST_TAGS = ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfServices",
             "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization")
SPLIT_COSTS = _us_gaap(*COST_TAGS)

#: Costs of revenue by definition, tagged on a line of their own.
OTHER_COSTS_OF_REVENUE = _us_gaap(
    "OtherCostOfOperatingRevenue",  # AT&T: all but equipment; PulteGroup: financial services
    "DirectCostsOfLeasedAndRentedPropertyOrEquipment",  # American Tower: its towers
    "CostOfGoodsAndServicesSoldAmortization",  # Intuit: acquired technology
    "CostOfGoodsAndServicesSoldDepreciation",
    "CostOfOtherPropertyOperatingExpense",  # Host Hotels
)

#: Every tag that is a cost of revenue, or a revenue, once found in the tree.
COSTS = SPLIT_COSTS | OTHER_COSTS_OF_REVENUE
REVENUES = _us_gaap(
    "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
    "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet", "SalesRevenueGoodsNet",
    "SalesRevenueServicesNet", "RegulatedAndUnregulatedOperatingRevenue", "RevenuesNetOfInterestExpense",
)

#: Lines that come after the gross profit: overheads, research, depreciation
#: and amortization, one-off charges, gains, financing. A line that is not
#: here refuses the sum, so an omission costs a figure, never a wrong one.
BELOW_GROSS_PROFIT = _us_gaap(
    # Overheads and research
    "SellingGeneralAndAdministrativeExpense", "GeneralAndAdministrativeExpense", "SellingAndMarketingExpense",
    "OtherSellingGeneralAndAdministrativeExpense", "ProvisionForDoubtfulAccounts", "PreOpeningCosts",
    "ResearchAndDevelopmentExpense", "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost",
    "ResearchAndDevelopmentExpenseSoftwareExcludingAcquiredInProcessCost",
    # Depreciation and amortization shown on their own line
    "DepreciationAndAmortization", "DepreciationDepletionAndAmortization",
    "DepreciationAmortizationAndAccretionNet", "AmortizationOfIntangibleAssets",
    # Impairments, restructuring, acquisitions, litigation
    "AssetImpairmentCharges", "OtherAssetImpairmentCharges", "GoodwillImpairmentLoss",
    "GoodwillAndIntangibleAssetImpairment", "ImpairmentOfIntangibleAssetsFinitelived", "RestructuringCharges",
    "RestructuringAndRelatedCostIncurredCost", "RestructuringSettlementAndImpairmentProvisions",
    "OtherRestructuringCosts", "SeveranceCosts1", "BusinessCombinationAcquisitionRelatedCosts",
    "BusinessCombinationIntegrationRelatedCosts", "MergerAndAcquisitionCosts", "LossContingencyLossInPeriod",
    "LitigationSettlementExpense",
    # Gains and losses
    "GainLossOnDispositionOfAssets1", "GainLossOnSaleOfBusiness",
    "AssetsDisposedOfByMethodOtherThanSaleInPeriodOfDispositionGainLossOnDisposition1",
    "GainLossOnSalesOfAssetsAndAssetImpairmentCharges", "GainsLossesOnSalesOfInvestmentRealEstate",
    "DisposalGroupNotDiscontinuedOperationGainLossOnDisposal", "SaleAndLeasebackTransactionGainLossNet",
    "GainOnBusinessInterruptionInsuranceRecovery", "GainsLossesOnExtinguishmentOfDebt",
    # Other income, financing, pensions
    "OtherOperatingIncome", "OtherOperatingIncomeExpenseNet", "OtherIncome", "OtherNonoperatingIncomeExpense",
    "NonoperatingIncomeExpense", "IncomeLossFromEquityMethodInvestments", "InterestExpense",
    "InterestExpenseNonoperating", "InterestIncomeExpenseNet", "InterestIncomeExpenseNonoperatingNet",
    "InvestmentIncomeInterest", "FinancingInterestExpense", "InterestAndFeeIncomeLoansHeldForSaleMortgages",
    "NetPeriodicDefinedBenefitsExpenseReversalOfExpenseExcludingServiceCostComponent",
) | {
    # Tags of the companies themselves, read in their 10-Ks on 2026-12-27
    "bkr:RestructuringImpairmentAndOther",
    "cci:AcquisitionAndIntegrationCosts",
    "ge:BenefitCostIncomeNonoperating",
    "ge:InterestAndOtherFinancialCharges",
    "hal:SAPS4UpgradeExpense",
    "hpe:FinancingInterestExpensesIncludingDivestitures",
    "hpe:GainLossFromCatastrophe",
    "hpe:GainLossOnRecoveriesAndCatastrophes",
    "hpe:TransformationCosts",
    "len:ContributionExpense",  # to the Lennar Foundation
    "lvs:AmortizationOfLeaseholdInterestsInLand",
    "lvs:CorporateExpense",
    "mar:BusinessCombinationAcquisitionAndIntegrationRelatedCosts",
    "mar:BusinessCombinationAcquisitionAndIntegrationRelatedCostsAndOther",
    "mar:DepreciationAmortizationAndOtherExcludingCapitalizedContractCostAmortization",
    "mar:DepreciationAmortizationandOtherExcludingCapitalizedContractCostAmortization",
    "mar:RestructuringAndMergerRelatedChargesRecoveriesAndOther",
    "mar:RestructuringAndMergerRelatedCosts",
    "mar:RestructuringChargesAndBusinessCombinationAcquisitionAndIntegrationRelatedCosts",
    "mar:RestructuringChargesAndBusinessCombinationAcquisitionAndIntegrationRelatedCostsAndOther",
    "mgm:CorporateIncomeExpense",
    "mgm:PreopeningAndStartUpIncomeExpense",
    "mgm:PropertyTransactionsNet",
    "regn:AcquiredInProcessResearchAndDevelopment",
    "slb:EquityMethodInvestmentOtherThanTemporaryImpairmentAndForeignCurrencyDevaluationLoss",
    "slb:GainLossOnFormationOfJointVenture",
    "slb:InterestIncomeAndOther",
    "t:GoodwillImpairmentLossAndAssetsDisposedOfByMethodOtherThanSaleInPeriodOfDispositionLossOnDisposition",
    "tmo:RestructuringAndOtherCostsIncomeNet",
    "txt:SpecialCharges",
    "wynn:ProjectAbandonmentCosts",
}
#: The same, for one company only: a line that comes after the gross profit
#: there and is a cost of what is sold elsewhere.
BELOW_GROSS_PROFIT_OF: Dict[int, frozenset] = {
    # C.H. Robinson buys the transport it sells: its personnel is an overhead,
    # which a hospital's or a railroad's is not.
    1043277: _us_gaap("LaborAndRelatedExpense"),
    # American Tower's "other operating expenses": impairments, disposals, acquisitions.
    1053507: _us_gaap("OtherCostAndExpenseOperating"),
}

#: Companies whose total is a part: every 10-K of theirs is read. The tower
#: companies tag their services as the cost of goods and services, and the
#: cost of the towers, twenty times larger, apart.
PARTIAL_TOTALS = (
    1051470,  # Crown Castle, every year
    1053507,  # American Tower, until its 10-K for 2019
)

PRODUCT_AXIS = "srt:ProductOrServiceAxis"

#: The total of the costs: an equation may stop there.
TOTAL_COSTS = _us_gaap("CostsAndExpenses")
#: The totals tried for a filing whose tree leaves the cost out.
_OPERATING_INCOME = "us-gaap:OperatingIncomeLoss"
_FALLBACK_TOTALS = ("us-gaap:CostsAndExpenses", "us-gaap:OperatingExpenses")
_FALLBACK_OVERHEADS = ("us-gaap:SellingGeneralAndAdministrativeExpense", "us-gaap:GeneralAndAdministrativeExpense")
_FALLBACK_RESEARCH = ((), ("us-gaap:ResearchAndDevelopmentExpense",))

#: From the least to the most informative refusal.
_REFUSALS = ("no_equation", "not_adding_up", "partial_statement", "other_costs")

Period = Tuple[date, date]
#: {concept: {dimensions: fact}} of one period.
Figures = Dict[str, Dict[tuple, Fact]]


@dataclass(frozen=True)
class SplitCost:
    """What a filing says of one fiscal year's cost of revenue."""

    period: Period
    status: str
    value: Optional[float] = None
    formula: Optional[str] = None
    check_formula: Optional[str] = None
    detail: Optional[str] = None


def local(name: str) -> str:
    """A tag or member as `fundamentals.items` writes it: us-gaap's without
    their prefix, a company's own with it."""
    return name[len("us-gaap:"):] if name.startswith("us-gaap:") else name


def split_costs(filing: FilingXbrl, cik: int) -> List[SplitCost]:
    """One result per fiscal year of the filing's income statement that has a
    cost of revenue by line and no total, or a total proved to be a part."""
    years: Dict[Period, Figures] = defaultdict(lambda: defaultdict(dict))
    for fact in filing.facts:
        if fact.unit == "USD" and ANNUAL_DAYS[0] <= (fact.end - fact.start).days <= ANNUAL_DAYS[1]:
            years[(fact.start, fact.end)][fact.concept][fact.dimensions] = fact
    results = []
    for period, figures in sorted(years.items(), key=lambda y: (y[0][1], y[0][0])):
        tagged = _tagged_total(figures)
        if tagged is not None:
            whole = _whole_cost(filing.trees, figures, period, cik, tagged)
            if whole is not None:
                results.append(whole)
            continue
        if any(len(d) == 1 for c in SPLIT_COSTS for d in figures.get(c, {})) and _has_statement(figures):
            results.append(_split_cost(filing.trees, figures, period, cik))
    return results


def _tagged_total(figures: Figures) -> Optional[float]:
    """The cost `fundamentals-items` reads from the tags without a dimension."""
    of = {c: figures[f"us-gaap:{c}"][()].value for c in COST_TAGS if () in figures.get(f"us-gaap:{c}", {})}
    for tags in (COST_TAGS[:1], COST_TAGS[1:2], COST_TAGS[2:4], COST_TAGS[4:]):
        if any(t in of for t in tags):
            return sum(of.get(t, 0.0) for t in tags)
    return None


def _whole_cost(trees: Dict[str, Tree], figures: Figures, period: Period, cik: int,
                tagged: float) -> Optional[SplitCost]:
    """The proved cost of a year whose tagged total is only a part of it, else
    None: the total stands unless the statement contradicts it."""
    parts = {c: {d: f for d, f in of.items() if d} if c in SPLIT_COSTS else of for c, of in figures.items()}
    for candidate in (figures, parts):
        result = _split_cost(trees, candidate, period, cik)
        if result.status == "verified":
            larger = result.value > tagged * (1 + MAX_GAP)
            return replace(result, detail=f"tagged without a dimension: {tagged:.0f}") if larger else None
    return None


def _has_statement(figures: Figures) -> bool:
    """Whether the period is one of the income statement, not of a note."""
    return any(() in figures.get(c, {}) for c in (
        "us-gaap:NetIncomeLoss", "us-gaap:ProfitLoss", _OPERATING_INCOME, *TOTAL_COSTS))


def _split_cost(trees: Dict[str, Tree], figures: Figures, period: Period, cik: int) -> SplitCost:
    attempts = [a for tree in trees.values() for a in _attempts(tree, figures, period, cik)]
    if not attempts:
        attempts = [a for tree in _fallback_trees(trees, figures) for a in _attempts(tree, figures, period, cik)
                    if a.status == "verified"]
    if not attempts:
        return SplitCost(period, "no_equation", detail="no calculation of the filing holds the cost of revenue")
    verified = [a for a in attempts if a.status == "verified"]
    refused = max((a for a in attempts if a.status != "verified"),
                  key=lambda a: _REFUSALS.index(a.status), default=None)
    # An equation that holds and shows another cost of what is sold wins over
    # one that does not show it (a segment note).
    if not verified or (refused is not None and refused.status == "other_costs"):
        return refused
    if len({a.value for a in verified}) > 1:
        sums = ", ".join(sorted(f"{a.value:.0f}" for a in verified))
        return SplitCost(period, "not_adding_up", detail=f"several sums verify: {sums}")
    return verified[0]


def _attempts(tree: Tree, figures: Figures, period: Period, cik: int) -> Iterator[SplitCost]:
    """The result of each equation of one tree that holds a split cost."""
    for parent, children in tree.items():
        if () not in figures.get(parent, {}) or not any(c in SPLIT_COSTS for c, _ in children):
            continue
        axes = sorted({d[0][0] for c, _ in children if c in SPLIT_COSTS
                       for d in figures.get(c, {}) if len(d) == 1})
        if not axes and any(() in figures.get(c, {}) for c, _ in children if c in SPLIT_COSTS):
            axes = [PRODUCT_AXIS]  # a tagged total: nothing to add up on an axis
        for axis in axes:
            yield _attempt(tree, parent, axis, figures, period, cik)


def _on_axis(figures: Figures, concept: str, axis: str) -> List[Fact]:
    """The total of a line if it is tagged, else its parts along the axis."""
    of = figures.get(concept, {})
    if () in of:
        return [of[()]]
    return [f for d, f in sorted(of.items()) if len(d) == 1 and d[0][0] == axis]


def _attempt(tree: Tree, parent: str, axis: str, figures: Figures, period: Period, cik: int) -> SplitCost:
    total = figures[parent][()]
    cost, rest, tolerance = 0.0, total.value, total.rounding
    formula: List[str] = []
    check = local(parent)
    cost_weight = next(w for c, w in tree[parent] if c in SPLIT_COSTS)
    for concept, weight in tree[parent]:
        facts = _on_axis(figures, concept, axis)
        value = sum(f.value for f in facts)
        tolerance += sum(f.rounding for f in facts)
        if concept in COSTS:
            if not facts:
                continue
            cost += value * weight / cost_weight
            formula.append(_term(concept, facts))
        elif value:
            rest -= weight * value
            check += (" - " if weight > 0 else " + ") + _term(concept, facts)
    implied = rest / cost_weight
    text = " + ".join(formula)
    if cost <= 0 or abs(cost - implied) > min(tolerance, MAX_GAP * cost):
        return SplitCost(period, "not_adding_up", formula=text, check_formula=check,
                         detail=f"the parts add up to {cost:.0f}, the equation asks for {implied:.0f}")

    others, whole = _other_lines(tree, parent, axis, figures, cik)
    if others:
        return SplitCost(period, "other_costs", formula=text, check_formula=check, detail=", ".join(others))
    if not whole:
        return SplitCost(period, "partial_statement", formula=text, check_formula=check,
                         detail=f"{local(parent)} is not tied to the revenue")
    return SplitCost(period, "verified", value=cost, formula=text, check_formula=check)


def _term(concept: str, facts: List[Fact]) -> str:
    if not facts[0].dimensions:
        return local(concept)
    axis = facts[0].dimensions[0][0]
    return f"{local(concept)}[{local(axis)}: {' + '.join(local(f.dimensions[0][1]) for f in facts)}]"


def _other_lines(tree: Tree, parent: str, axis: str, figures: Figures, cik: int) -> Tuple[List[str], bool]:
    """The lines between the cost and the revenue that are not known to come
    after the gross profit, and whether the revenue, or the total of the
    costs, was reached."""
    known = BELOW_GROSS_PROFIT | BELOW_GROSS_PROFIT_OF.get(cik, frozenset())
    others: List[str] = []
    node, seen = parent, {parent}
    came_from = None
    while True:
        children = [c for c, _ in tree[node]]
        if came_from in TOTAL_COSTS:  # every cost has been seen
            return others, True
        for concept in children:
            if concept == came_from or concept in COSTS or concept in REVENUES:
                continue
            facts = _on_axis(figures, concept, axis)
            # An overhead is not split by product: a line that is, is a cost
            # of the product whatever its tag (Host Hotels' management fees).
            by_product = bool(facts) and bool(facts[0].dimensions) and axis == PRODUCT_AXIS
            if concept in known and not by_product:
                continue
            if any(f.value for f in facts):
                others.append(f"{_term(concept, facts)} = {sum(f.value for f in facts):.0f}")
        if any(c in REVENUES for c in children):
            return others, True
        above = [p for p, cs in tree.items() if p not in seen and any(c == node for c, _ in cs)]
        if not above:
            return others, not seen.isdisjoint(TOTAL_COSTS)
        came_from, node = node, above[0]
        seen.add(node)


def _fallback_trees(trees: Dict[str, Tree], figures: Figures) -> Iterator[Tree]:
    """Equations for a filing whose trees leave the split cost out."""
    costs = sorted(c for c in SPLIT_COSTS if c in figures)
    for tree in trees.values():
        lines = tree.get(_OPERATING_INCOME, [])
        if lines and not any(c in REVENUES or c in COSTS or c in TOTAL_COSTS for c, _ in lines):
            for cost, revenue in product(costs, sorted(c for c in REVENUES if c in figures)):
                yield {_OPERATING_INCOME: [(revenue, 1.0), (cost, -1.0), *lines]}
    for cost, total, overhead, research in product(
            costs, _FALLBACK_TOTALS, _FALLBACK_OVERHEADS, _FALLBACK_RESEARCH):
        lines = [(line, 1.0) for line in (overhead, *research)]
        if all(() in figures.get(c, {}) for c, _ in [(total, 1.0), *lines]):
            yield {total: [(cost, 1.0), *lines], _OPERATING_INCOME: [("us-gaap:Revenues", 1.0), (total, -1.0)]}


class SecSplitCosts(Source):
    name = "sec-split-costs"
    description = "Cost of revenue of 10-Ks that split it by product or service, when the sum is proved"
    write_mode = WriteMode.SNAPSHOT
    inputs = ("sec-fundamentals",)
    #: The table it reads (schema, name), a test schema in the tests.
    facts = ("fundamentals", "sec_facts")
    #: As sec-fundamentals: a missed run is caught up by the next ones.
    lookback_days = 30
    #: A table of fiscal years, not a series that grows by day.
    coverage = ()

    table = TableSpec(
        schema="fundamentals",
        name="sec_split_costs",
        columns=(
            Column("cik", "INTEGER", nullable=False),
            Column("accession", "TEXT", nullable=False),
            Column("period_start", "DATE"),
            Column("period_end", "DATE", nullable=False),
            Column("duration_days", "INTEGER", nullable=False),
            Column("status", "TEXT", nullable=False),
            Column("value", "DOUBLE PRECISION"),
            Column("formula", "TEXT"),
            Column("check_formula", "TEXT"),
            Column("detail", "TEXT"),
            Column("form", "TEXT", nullable=False),
            Column("filed", "DATE", nullable=False),
            Column("computed_at", "TIMESTAMPTZ", nullable=False),
        ),
        primary_key=("cik", "accession", "period_end", "duration_days"),
        snapshot_key=("cik", "accession"),
        indexes=(("filed",),),
    )

    def fetch(self, window: Window) -> pd.DataFrame:
        raise NotImplementedError("sec-split-costs reads the database: see frames")

    def frames(self, db, window: Window) -> Iterator[pd.DataFrame]:
        with db.connect() as conn:
            if conn.execute("SELECT to_regclass(%s)", (".".join(self.facts),)).fetchone()[0] is None:
                logger.warning("%s: %s does not exist yet", self.name, ".".join(self.facts))
                return
            due = self._due(conn, None if window.full else window.start)
        logger.info("%s: %d filings without a total cost of revenue", self.name, len(due))
        if not due:
            return
        client = SecClient()
        skipped: List[tuple] = []
        yield from self._read(client, due, skipped)
        if skipped:
            logger.info("%s: %d filings skipped, tried once more", self.name, len(skipped))
            missing: List[tuple] = []
            try:
                yield from self._read(client, skipped, missing)
            except EdgarUnavailable as exc:  # all the others are read: not a failed run
                logger.warning("%s: %s", self.name, exc)
            if missing:
                logger.warning("%s: %d of %d filings not read, left to the next run: %s", self.name, len(missing),
                               len(due), ", ".join(f"{cik} {accession}" for cik, accession, *_ in missing))

    def _read(self, client: SecClient, filings: Sequence[tuple], skipped: List[tuple]) -> Iterator[pd.DataFrame]:
        """The rows of the filings, a frame for each `FILINGS_PER_FRAME`; those
        that could not be read are added to `skipped`, and with them all those
        that remain when it gives up."""
        in_a_row = 0
        for i in range(0, len(filings), FILINGS_PER_FRAME):
            rows: List[tuple] = []
            for n, filing in enumerate(filings[i:i + FILINGS_PER_FRAME], start=i + 1):
                try:
                    rows.extend(self._rows(client, *filing))
                    in_a_row = 0
                except (EdgarUnavailable, zipfile.BadZipFile, ParseError) as exc:
                    logger.warning("%s: filing %s %s skipped: %s", self.name, filing[0], filing[1], exc)
                    skipped.append(filing)
                    in_a_row += 1
                    if in_a_row == MAX_FAILURES_IN_A_ROW:
                        # What was read is kept.
                        skipped.extend(filings[n:])
                        if rows:
                            yield self._frame(rows)
                        raise EdgarUnavailable(f"{in_a_row} filings in a row could not be read; "
                                               "run again without --full to resume") from exc
            frame = self._frame(rows)
            logger.info("%s: %d of %d filings done, %d skipped so far, %s", self.name,
                        min(i + FILINGS_PER_FRAME, len(filings)), len(filings), len(skipped),
                        frame["status"].value_counts().to_dict())
            yield frame

    def _frame(self, rows: List[tuple]) -> pd.DataFrame:
        frame = pd.DataFrame(rows, columns=self.table.column_names)
        # NULL where refused, not NaN.
        return frame.astype(object).where(frame.notna(), None)

    def _due(self, conn, since: Optional[date]) -> List[tuple]:
        """(cik, accession, form, filed, period_start, period_end) of the
        10-Ks whose latest fiscal year has an income and no total cost: all of
        them, or those filed since `since` and those never read."""
        unread = sql.SQL("TRUE")
        if conn.execute("SELECT to_regclass(%s)", (self.table.qualified,)).fetchone()[0] is not None:
            unread = sql.SQL("NOT EXISTS (SELECT 1 FROM {} s WHERE s.cik = f.cik AND s.accession = f.accession)").format(
                sql.Identifier(self.table.schema, self.table.name))
        query = sql.SQL("""
            WITH annual AS (
                SELECT cik, accession, form, filed, period_start, period_end, concept FROM {facts} f
                WHERE form IN ('10-K', '10-K/A') AND unit = 'USD' AND duration_days BETWEEN %(low)s AND %(high)s
                  AND concept = ANY(%(concepts)s) AND (%(since)s::date IS NULL OR filed >= %(since)s OR {unread})
            ), latest AS (
                SELECT DISTINCT ON (cik, accession) cik, accession, form, filed, period_start, period_end
                FROM annual ORDER BY cik, accession, period_end DESC, period_start
            )
            SELECT * FROM latest l WHERE cik = ANY(%(partial)s) OR NOT EXISTS (
                SELECT 1 FROM annual a WHERE a.cik = l.cik AND a.accession = l.accession
                  AND a.period_end = l.period_end AND a.concept = ANY(%(costs)s))
            ORDER BY filed, cik, accession
        """).format(facts=sql.Identifier(*self.facts), unread=unread)
        return conn.execute(query, {
            "low": ANNUAL_DAYS[0], "high": ANNUAL_DAYS[1], "since": since, "costs": list(COST_TAGS),
            "partial": list(PARTIAL_TOTALS),
            "concepts": [*COST_TAGS, "NetIncomeLoss", "ProfitLoss", "OperatingIncomeLoss"],
        }).fetchall()

    def _rows(self, client: SecClient, cik: int, accession: str, form: str, filed: date,
              period_start: date, period_end: date) -> Iterator[tuple]:
        now = datetime.now(timezone.utc)
        filing = fetch_filing(client, cik, accession)
        results = split_costs(filing, cik) if filing is not None else []
        if not any(r.period[1] == period_end for r in results):
            detail = "no XBRL instance" if filing is None else None
            results.append(SplitCost((period_start, period_end), "no_split_cost", detail=detail))
        for r in results:
            start, end = r.period
            yield (cik, accession, start, end, (end - start).days, r.status, r.value, r.formula, r.check_formula,
                   r.detail, form, filed, now)
