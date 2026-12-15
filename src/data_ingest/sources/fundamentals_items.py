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
from the year. Only facts in USD are read.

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
  `RevenuesNetOfInterestExpense` (banks and brokers).
- `cost_of_goods_sold` (Compustat COGS): `CostOfRevenue` (the total, of
  which `CostOfGoodsAndServicesSold` is usually a part), else
  `CostOfGoodsAndServicesSold`, else `CostOfGoodsSold + CostOfServices`
  (what is tagged of the two, their names before 2018), else
  `CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization`.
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

What can be wrong:

- **A tag means what the company made it mean.** `Revenues` is the total for
  most companies but has been used for one line of a multi-line revenue;
  `CostOfRevenue` may include depreciation for one firm and not another.
  The preference order picks the usual meaning, it does not check it.
- **The universe is `sec-fundamentals`'** (today's S&P 500, under today's
  symbols): a former member has no facts, hence no items, and a company
  that joined the index after the last `sec-fundamentals --full` has only
  the filings of the routine runs since. `fundamentals.item_coverage`
  measures it; docs/fundamentals-items.md has the measured shares.
- **Banks have no cost of goods sold** and often no `Revenues`: their gross
  profit is missing, which is right, not a gap to fill.
- **A component missing from one filing** makes `book_equity` treat it as
  zero (deferred taxes, preferred stock) and `debt_total` likewise; the
  other items have no row. Compare `concept` across a company's filings to
  see a change of tag.
- **Only non-dimensional facts** reach `sec_facts` (EDGAR's company facts
  API): a figure a company tags only on a segment or class axis is absent.

Runs: a routine run computes every filing with a fact filed in the
lookback, and every filing of `sec_facts` that has no item yet (the first
run, a company `sec-fundamentals` backfilled). `--full` recomputes them all:
the command after a change of mapping, or after `sec-fundamentals --full`
added concepts to filings already computed. Rows are replaced per filing
(snapshot on `cik, accession`), so an item a new mapping no longer produces
disappears with the recompute. A filing whose facts give no item at all (a
handful) is due again on every run, which costs nothing worth avoiding.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Dict, Iterator, List, Sequence, Tuple

import numpy as np
import pandas as pd
from psycopg import sql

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
    count as zero when absent. `concept` names the tags actually used."""

    plus: Tuple[str, ...]
    minus: Tuple[str, ...] = ()
    optional: Tuple[str, ...] = ()


def tag(name: str) -> Rule:
    return Rule((name,))


def diff(a: str, b: str) -> Rule:
    return Rule((a,), (b,))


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

ITEMS: Tuple[str, ...] = (
    "total_assets", "stockholders_equity", "deferred_taxes", "preferred_stock", "book_equity",
    "revenue", "cost_of_goods_sold", "gross_profit", "net_income", "dividends",
    "debt_current", "debt_long_term", "debt_total",
)


def concepts_read() -> List[str]:
    """Every XBRL concept the mapping reads (sec-fundamentals must store them)."""
    names = {"GrossProfit", "DebtLongtermAndShorttermCombinedAmount"}
    for rules in (*INSTANT_ITEMS.values(), *DEBT_CURRENT_PARTS, *DURATION_ITEMS.values()):
        for rule in rules:
            names.update(rule.plus)
            names.update(rule.minus)
    return sorted(names)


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


def compute_items(facts: pd.DataFrame) -> pd.DataFrame:
    """The items (in `FundamentalsItems.table` column order) of the facts given,
    which must hold every fact of each filing they touch."""
    columns = FundamentalsItems.table.column_names
    facts = facts[(facts["unit"] == "USD") & facts["concept"].isin(concepts_read())]
    if facts.empty:
        return pd.DataFrame(columns=columns)
    meta = facts.groupby(_GROUP, sort=False)[_META].first()
    wide = facts.pivot_table(index=_GROUP, columns="concept", values="value", aggfunc="first")
    wide = wide.reindex(meta.index)
    instant = wide.index.get_level_values("duration_days") == 0

    results: Dict[str, Tuple[pd.Series, pd.Series]] = {}
    for item, rules in INSTANT_ITEMS.items():
        v, c = _coalesce(wide, rules)
        results[item] = (v.where(instant), c.where(instant))
    for item, rules in DURATION_ITEMS.items():
        v, c = _coalesce(wide, rules)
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
    for item in ITEMS:
        v, c = results[item]
        keep = v.notna().to_numpy()
        if not keep.any():
            continue
        part = base.loc[keep].copy()
        part["item"] = item
        part["value"] = v.to_numpy()[keep]
        part["concept"] = c.to_numpy()[keep]
        frames.append(part)
    if not frames:
        return pd.DataFrame(columns=columns)
    out = pd.concat(frames, ignore_index=True)
    out.loc[out["duration_days"] == 0, "period_start"] = None
    out["fiscal_year"] = out["fiscal_year"].astype("Int64")
    return out[columns].reset_index(drop=True)


class FundamentalsItems(Source):
    name = "fundamentals-items"
    description = "Named accounting items (book equity, revenue, debt...) from the SEC XBRL facts"
    write_mode = WriteMode.SNAPSHOT
    inputs = ("sec-fundamentals",)
    #: The table it reads (schema, name), a test schema in the tests.
    facts = ("fundamentals", "sec_facts")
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
                facts = self._facts(conn, part, sorted(a for cik in part for a in due[cik]))
            items = compute_items(facts)
            logger.info("%s: %d filings, %d items", self.name, facts["accession"].nunique(), len(items))
            yield items

    def _sql(self, table: Tuple[str, str]) -> sql.Composed:
        return sql.SQL("{}.{}").format(sql.Identifier(table[0]), sql.Identifier(table[1]))

    def _due(self, conn, since) -> Dict[int, set]:
        """{cik: accessions} to compute: every filing with a fact the mapping
        reads, or only those with one filed since `since` and those not
        computed yet."""
        facts = self._sql(self.facts)
        relevant = sql.SQL("unit = 'USD' AND concept = ANY(%s)")
        params: list = [concepts_read()]
        query = sql.SQL("SELECT DISTINCT cik, accession FROM {} f WHERE {}").format(facts, relevant)
        computed = conn.execute("SELECT to_regclass(%s)", (self.table.qualified,)).fetchone()[0] is not None
        if since and computed:  # else every filing is due
            params.append(since)
            query += sql.SQL(
                " AND (filed >= %s OR NOT EXISTS (SELECT 1 FROM {} i WHERE i.cik = f.cik AND i.accession = f.accession))"
            ).format(self._sql((self.table.schema, self.table.name)))
        due: Dict[int, set] = {}
        for cik, accession in conn.execute(query, params).fetchall():
            due.setdefault(cik, set()).add(accession)
        return due

    def _facts(self, conn, ciks: List[int], accessions: List[str]) -> pd.DataFrame:
        """The facts the mapping reads, of the filings given: a filing is
        computed whole."""
        query = sql.SQL(
            "SELECT {cols} FROM {t} WHERE cik = ANY(%s) AND accession = ANY(%s) "
            "AND unit = 'USD' AND concept = ANY(%s)"
        ).format(cols=sql.SQL(", ").join(sql.Identifier(c) for c in FACT_COLUMNS), t=self._sql(self.facts))
        rows = conn.execute(query, [ciks, accessions, concepts_read()]).fetchall()
        return pd.DataFrame(rows, columns=FACT_COLUMNS)
