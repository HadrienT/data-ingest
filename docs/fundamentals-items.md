# Named accounting items

`fundamentals-items` reads the raw XBRL facts of `sec-fundamentals`
(`fundamentals.sec_facts`) and writes `fundamentals.items`: one row per
(company, item, period, filing). `fundamentals-item-coverage` writes
`fundamentals.item_coverage`: per year, the share of the S&P 500 members of
the time that have each item. The full mapping, with every fallback, is the
docstring of `src/data_ingest/sources/fundamentals_items.py`; this page is
the summary, how to read the tables, and what was measured.

## Items

| Item | Definition | Tags, in order of preference |
|---|---|---|
| `total_assets` | Compustat AT | `Assets`, `LiabilitiesAndStockholdersEquity` |
| `stockholders_equity` | Compustat SEQ (parent, preferred included) | `StockholdersEquity`; `StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest - MinorityInterest`; `Assets - Liabilities` |
| `deferred_taxes` | Compustat TXDITC | `DeferredIncomeTaxLiabilitiesNet`, `DeferredTaxLiabilitiesNoncurrent`, each plus `AccumulatedDeferredInvestmentTaxCredit` when tagged |
| `preferred_stock` | redemption, else liquidating, else par value | `PreferredStockRedemptionAmount`, `PreferredStockLiquidationPreferenceValue`, `PreferredStockValue`, `PreferredStockValueOutstanding` |
| `book_equity` | Fama-French: SEQ + TXDITC - PS | needs `stockholders_equity`; the other two count as zero when not tagged |
| `revenue` | Compustat REVT | `Revenues`, `RevenueFromContractWithCustomerExcludingAssessedTax`, `SalesRevenueNet`, `RevenueFromContractWithCustomerIncludingAssessedTax`, `SalesRevenueGoodsNet + SalesRevenueServicesNet`, `RevenuesNetOfInterestExpense` |
| `cost_of_goods_sold` | Compustat COGS | `CostOfRevenue`, `CostOfGoodsAndServicesSold`, `CostOfGoodsSold + CostOfServices`, `CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization` |
| `gross_profit` | Novy-Marx (2013): REVT - COGS | `GrossProfit`, else `revenue - cost_of_goods_sold` |
| `net_income` | attributable to the parent | `NetIncomeLoss`, `NetIncomeLossAvailableToCommonStockholdersBasic`, `ProfitLoss` |
| `dividends` | common dividends (Compustat DVC) | `PaymentsOfDividendsCommonStock`, `PaymentsOfDividends`, `DividendsCommonStockCash`, `DividendsCommonStock` |
| `debt_current` | Compustat DLC | `DebtCurrent`; else current maturities (`LongTermDebtCurrent`, `LongTermDebtAndCapitalLeaseObligationsCurrent`) + short-term borrowings (`ShortTermBorrowings`, `CommercialPaper`) |
| `debt_long_term` | Compustat DLTT | `LongTermDebtNoncurrent`, `LongTermDebtAndCapitalLeaseObligations`, `LongTermDebt - LongTermDebtCurrent` |
| `debt_total` | DLTT + DLC | `debt_long_term + debt_current` (a missing term as zero); else `DebtLongtermAndShorttermCombinedAmount` |

When no tag of an item is present in a filing for a period, the item has
**no row**: a missing figure is never written as a zero. A zero the filing
tagged itself (preferred stock "none issued", often tagged 0) is kept.
`concept` holds the tag or the formula that gave each value, so a change of
tag across a company's filings is visible.

## Reading it point in time

Each row is computed from one filing (`accession`), for one period
(`period_end`, `duration_days`: 0 for a balance sheet, ~91 for a quarter,
~182 and ~273 for years to date, ~364 for a fiscal year). A value is known
from `filed`. A 10-K repeats, and sometimes restates, the previous year:
each filing keeps its row. The book equity of the last fiscal year a
backtest could read on day `:d`:

```sql
SELECT DISTINCT ON (cik) cik, tickers, period_end, value, filed
FROM fundamentals.items
WHERE item = 'book_equity' AND filed <= :d
  AND form IN ('10-K', '10-K/A')
ORDER BY cik, period_end DESC, filed DESC;
```

`fiscal_year` and `fiscal_period` are the filing's, as EDGAR gives them,
not the figure's: read the period from `period_end` and `duration_days`.

## Coverage

`fundamentals.item_coverage` has one row per (year, item), measured on
December 31st (today for the current year), point in time:

- `members`: the tickers in the S&P 500 that day (`prices.sp500_membership`);
- `members_with_facts`: those matched to a company of `fundamentals.items`;
- `members_with_item` / `share`: those with a figure filed on or before the
  day for a period ended within 18 months;
- `members_with_annual` / `share_annual`: the same with a fiscal year's
  figure (a 350-380 day flow, or a balance sheet from a 10-K).

It is a table rather than a script's output so that a backtest can ask it,
in SQL and before it runs, from which year a signal sees enough of the
index; it is recomputed after each run of its inputs, so it never describes
an older state of the data than the one the backtest reads.

### Measured on 2026-12-15

On EDGAR's company facts for the 524 companies `sec_facts` held that day,
fetched with the concept list of this change (what `sec-fundamentals --full`
stores), against the membership history. `share_annual`, in percent of the
members of the time; "facts" is `members_with_facts / members`:

| Year | facts | book equity | assets | revenue | COGS | gross profit | net income | dividends | debt total |
|---|---|---|---|---|---|---|---|---|---|
| 2010 | 57 | 43 | 45 | 40 | 26 | 26 | 44 | 36 | 33 |
| 2012 | 61 | 55 | 57 | 53 | 35 | 36 | 57 | 46 | 46 |
| 2014 | 63 | 58 | 60 | 57 | 37 | 37 | 60 | 51 | 49 |
| 2016 | 69 | 65 | 67 | 63 | 41 | 41 | 67 | 56 | 55 |
| 2018 | 75 | 71 | 73 | 69 | 47 | 47 | 73 | 59 | 60 |
| 2020 | 83 | 81 | 82 | 80 | 53 | 54 | 81 | 68 | 68 |
| 2022 | 90 | 88 | 90 | 88 | 57 | 58 | 90 | 73 | 75 |
| 2024 | 97 | 94 | 95 | 94 | 61 | 62 | 95 | 75 | 80 |
| 2026 | 100 | 98 | 99 | 97 | 62 | 63 | 99 | 79 | 82 |

2009 is near zero for annual figures (3 %): XBRL became mandatory for the
largest filers in mid-2009, and their first tagged 10-Ks came in 2010.

What it says:

- **The universe, not the mapping, limits the early years.** Of the members
  that have facts, an annual book equity, total assets and net income are
  found for 90 to 99 % every year from 2011 (76 to 78 % in 2010, the year
  smaller filers started tagging), revenue for 85 to 98 %. The "facts" column is the limit: `sec-fundamentals`
  ingests today's members under today's symbols, so a member of 2010 that
  has since left the index, or changed its symbol, has no facts. Before a
  backtest uses the early years, that universe has to grow to the past
  members.
- **Gross profit and COGS stop at about two thirds.** Banks, insurers and
  REITs report no cost of goods sold: 29 % of the financial companies
  (SIC 6000-6799) have a gross profit, against 93 % outside finance,
  utilities and services. A gross-profitability signal runs on the
  non-financials, as Novy-Marx's does.
- **Dividends cover about four members in five**: a company that pays none
  usually tags nothing, and has no row.
- **Preferred stock and deferred taxes** (around half of the members) are
  absent mostly because the company has none, which book equity counts as
  zero.

Checks on the facts, where both alternatives are tagged in one filing
for one period (share within 1 %):

- `GrossProfit` against `revenue - CostOfRevenue`: 99.6 %; against
  `revenue - CostOfGoodsAndServicesSold`: 98 %; against `revenue -
  CostOfGoodsSold`: 92 %. Against `revenue -
  CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization`: none,
  since that cost leaves out depreciation; it comes last for that reason.
- `StockholdersEquity` against `StockholdersEquityIncluding...NoncontrollingInterest
  - MinorityInterest`: 99.6 %; against `Assets - Liabilities`: 68 %
  (noncontrolling interests and temporary equity): the last fallback, used
  for 3 % of the stockholders' equity rows.
- `Revenues` against `RevenueFromContractWithCustomerExcludingAssessedTax`:
  43 %, the former usually larger (it adds revenue outside ASC 606, such as
  leases): `Revenues` comes first because REVT is the total.
- `DebtLongtermAndShorttermCombinedAmount` against `debt_long_term +
  debt_current`: 80 % within 5 %, hence the sum first.

Which tag or formula gives each item (share of rows): stockholders' equity
from `StockholdersEquity` 94 %; revenue from `Revenues` 48 %, from
`RevenueFromContractWithCustomerExcludingAssessedTax` 23 %, from `SalesRevenueNet` 21 %, from the split goods and services
sales 4 %; gross profit from `GrossProfit` 65 %; net income from
`NetIncomeLoss` 85 %.
