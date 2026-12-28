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
| `revenue` | Compustat REVT | `Revenues`, `RevenueFromContractWithCustomerExcludingAssessedTax`, `SalesRevenueNet`, `RevenueFromContractWithCustomerIncludingAssessedTax`, `SalesRevenueGoodsNet + SalesRevenueServicesNet`, `RevenuesNetOfInterestExpense`; a later tag when the filing shows it is the total ([below](#a-revenue-tag-on-a-part-of-the-revenue-160)) |
| `cost_of_goods_sold` | Compustat COGS | `CostOfRevenue`, `CostOfGoodsAndServicesSold`, `CostOfGoodsSold + CostOfServices`, `CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization`; else, for a fiscal year, the verified sum of `fundamentals.sec_split_costs` ([below](#costs-split-by-product-92)); the rules of their own of eight companies ([below](#one-tag-per-cost-line-156)) |
| `gross_profit` | Novy-Marx (2013): REVT - COGS | `GrossProfit`, else `revenue - cost_of_goods_sold` |
| `net_income` | attributable to the parent | `NetIncomeLoss`, `NetIncomeLossAvailableToCommonStockholdersBasic`, `ProfitLoss` |
| `dividends` | common dividends (Compustat DVC) | `PaymentsOfDividendsCommonStock`, `PaymentsOfDividends`, `DividendsCommonStockCash`, `DividendsCommonStock` |
| `debt_current` | Compustat DLC | `DebtCurrent`; else current maturities (`LongTermDebtCurrent`, `LongTermDebtAndCapitalLeaseObligationsCurrent`) + short-term borrowings (`ShortTermBorrowings`, `CommercialPaper`) |
| `debt_long_term` | Compustat DLTT | `LongTermDebtNoncurrent`, `LongTermDebtAndCapitalLeaseObligations`, `LongTermDebt - LongTermDebtCurrent` |
| `debt_total` | DLTT + DLC | `debt_long_term + debt_current` (a missing term as zero); else `DebtLongtermAndShorttermCombinedAmount` |
| `shares_outstanding` | common shares outstanding, in shares, all classes | `dei:EntityCommonStockSharesOutstanding` (cover page), else `us-gaap:CommonStockSharesOutstanding` (balance sheet); one row per filing, see below |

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

## Shares outstanding

`shares_outstanding` is the input of market equity (quant-backtest B12):
the count of the latest filing known on a day, times the split ratios since
that filing, times the close. It differs from the other items in four ways.

- **One row per filing.** The cover-page count (`dei`) is dated a few days to
  weeks after the period end (the median is a week before `filed`), the
  balance-sheet count at the period end, so the two never share a
  `period_end` and the fallback is chosen per filing: the latest-dated count
  of `EntityCommonStockSharesOutstanding` when the filing tags it, else the
  latest-dated `CommonStockSharesOutstanding` (the current balance sheet,
  not the prior year's column). `period_end` is the date of the count,
  `duration_days` 0.
- **Split adjustment starts at `filed`.** SEC rules (SAB Topic 4C) have a
  split made before a filing is issued reflected in the share counts of that
  filing, the balance sheet's included. A consumer multiplies the count by
  the ratios of the splits from `filed` on: **a split on the filing day
  counts, one before it does not.** A split effective on the very day the
  filing went out may already be in the count; it is counted again, a rare
  error accepted for a simple rule.
- **Share classes are summed**, as Fama and French sum them, by the XBRL
  convention rather than by an addition here: `sec_facts` holds the facts of
  EDGAR's company facts API, which keeps only the facts without a dimension,
  and a share count without a class dimension is the total over the classes.
  A company that tags its cover-page count only per class has no `dei` fact
  and falls back to the balance-sheet total (Alphabet, News Corp), or has no
  row when that is per class too (Meta, Airbnb, DoorDash, Lennar, Tyson...).
  The data cannot tell a single class tagged without its dimension, a
  filer's error, from the total. Summing counts is right for market equity
  when the classes trade at about the same price; for Berkshire Hathaway's A
  and B shares (1 to 1,500) it would not be, and the consumer has to know.
  (Berkshire has a count only for 2009 to 2011.)
- **A zero is not a count.** A tagged zero, or a count dated after its own
  filing (a typo of the year), is not read and the next count is used: a
  listed company has shares, and a zero would make its market equity zero.

Where a filing tags both counts, 96 % agree within 5 %; about 0.5 % differ by
a factor near 1,000 (one of the two tagged in thousands), in either
direction. Nothing corrects it: a count that jumps a thousandfold between a
company's filings is to be distrusted.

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

### Measured on 2026-12-27, with the past members (#60)

On EDGAR's company facts for the 822 companies with facts among the 830 that
were in the index since mid-2009, loaded in a test database. `share_annual`, in
percent of the members of the time, every other year; in brackets, the same with
today's members only, as before #60:

| Year | facts | book equity | assets | revenue | COGS | gross profit | net income | dividends | debt total | shares |
|---|---|---|---|---|---|---|---|---|---|---|
| 2010 | 100 (58) | 68 (45) | 71 (46) | 65 (42) | 42 (26) | 43 (26) | 71 (46) | 56 (38) | 55 (35) | 70 (46) |
| 2012 | 100 (62) | 91 (57) | 94 (59) | 86 (54) | 57 (35) | 59 (36) | 94 (59) | 74 (48) | 76 (47) | 88 (55) |
| 2014 | 100 (64) | 93 (60) | 96 (62) | 89 (58) | 58 (36) | 60 (37) | 96 (61) | 79 (53) | 79 (51) | 90 (57) |
| 2016 | 100 (70) | 95 (67) | 96 (68) | 90 (64) | 58 (40) | 60 (41) | 96 (68) | 78 (57) | 79 (56) | 90 (63) |
| 2018 | 100 (77) | 96 (73) | 98 (75) | 91 (70) | 61 (46) | 63 (47) | 98 (74) | 78 (61) | 80 (61) | 91 (70) |
| 2020 | 100 (82) | 97 (80) | 98 (81) | 96 (79) | 64 (51) | 66 (52) | 98 (80) | 81 (67) | 81 (66) | 92 (75) |
| 2022 | 100 (87) | 97 (85) | 99 (86) | 97 (85) | 62 (53) | 64 (54) | 99 (86) | 80 (71) | 83 (72) | 92 (81) |
| 2024 | 100 (92) | 98 (90) | 99 (91) | 97 (90) | 62 (56) | 64 (57) | 99 (91) | 78 (73) | 83 (76) | 92 (85) |
| 2026 | 100 (100) | 98 (98) | 99 (99) | 97 (97) | 62 (62) | 63 (63) | 99 (99) | 79 (79) | 82 (82) | 91 (91) |

"facts" is rounded, and says that the company has facts, at any date. 2010 stays
low because smaller filers had not started tagging. From 2012 on, a
past member is about as well covered as a present one; its prices are another
matter (`prices.raw_daily` has few delisted companies).

### Measured on 2026-12-15, today's members only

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

`shares_outstanding`, measured the same day from the `sec_facts` stored
(before its first computation): 510 of the 529 companies have a count, from
29,679 filings by the cover page and 399 by the balance-sheet fallback; 19
companies use the fallback in their latest filing. In percent of the
members, any filing / a 10-K's count:

| Year | 2010 | 2012 | 2014 | 2016 | 2018 | 2020 | 2022 | 2024 | 2026 |
|---|---|---|---|---|---|---|---|---|---|
| share | 52 | 54 | 56 | 63 | 69 | 77 | 84 | 90 | 92 |
| share_annual | 44 | 53 | 56 | 62 | 69 | 76 | 83 | 89 | 91 |

It follows book equity a few points below; the 19 companies without any
count are mostly companies with several share classes that tag their counts
only per class.

2009 is near zero for annual figures (3 %): XBRL became mandatory for the
largest filers in mid-2009, and their first tagged 10-Ks came in 2010.

What it says:

- **The universe, not the mapping, limits the early years.** Of the members
  that have facts, an annual book equity, total assets and net income are
  found for 90 to 99 % every year from 2011 (76 to 78 % in 2010, the year
  smaller filers started tagging), revenue for 85 to 98 %. The "facts" column was the limit: `sec-fundamentals`
  read today's members only. It reads the past ones since #60 (table above).
- **Gross profit and COGS stop at about two thirds.** Banks, insurers and
  REITs report no cost of goods sold: 29 % of the financial companies
  (SIC 6000-6799) have a gross profit, against 93 % outside finance,
  utilities and services. A gross-profitability signal runs on the
  non-financials, as Novy-Marx's does. Who is missing, and why, is below.
- **Dividends cover about four members in five**: a company that pays none
  usually tags nothing, and has no row.
- **Preferred stock and deferred taxes** (around half of the members) are
  absent mostly because the company has none, which book equity counts as
  zero.

### Who has no gross profit (#90)

Measured on 2026-12-19, on the members of that day and their latest 10-K.
Sectors are GICS's, from Wikipedia's list of the members (there is no sector
table yet, #89). **307 of the 426 non-financial members (72 %) have an annual
gross profit**, 10 of the 77 financial ones. The other 119 non-financial
members tag none of the cost tags of the mapping without a dimension:

| Sector | Members | Gross profit | Cost split only | Expenses by nature | Not read |
|---|---|---|---|---|---|
| Materials | 24 | 24 | | | |
| Consumer Staples | 33 | 32 | | | 1 |
| Information Technology | 76 | 71 | 4 | 1 | |
| Health Care | 59 | 51 | 4 | 4 | |
| Consumer Discretionary | 48 | 34 | 8 | 6 | |
| Industrials | 83 | 56 | 13 | 13 | 1 |
| Real Estate | 30 | 13 | 2 | 14 | 1 |
| Energy | 21 | 9 | 6 | 4 | 2 |
| Communication Services | 22 | 9 | 3 | 9 | 1 |
| Utilities | 30 | 8 | 6 | 14 | 2 |
| **Non-financial** | **426** | **307** | **46** | **65** | **8** |

- **Cost split only**: the income statement of the 10-K uses a cost tag of
  the mapping, but not as an undimensioned total: by product and service, or
  by line of business (GE, RTX, GM, Thermo Fisher, Halliburton, Verizon).
  EDGAR's company facts API leaves out every figure with a dimension, so
  `sec_facts` does not hold it. The figure exists in the filing; whether its
  parts add up to the whole cost of revenue has to be checked per company
  (Con Edison's is one line among several).
- **Expenses by nature**: no cost of revenue on the income statement at all,
  only fuel, wages, maintenance, rent, depreciation: electric and gas
  utilities, REITs, railroads, airlines, truckers and parcel carriers,
  hospitals, oil and gas producers, cable and media, hotels and restaurants.
  There is no gross profit to read, and no row is right.
- **Not read**: no 10-K yet, or an income statement the check did not find
  (Exxon Mobil's, which reports crude and product purchases and production
  costs, but no cost of goods sold).

The "cost split only" companies are read since #92: next section.

**Nothing is derived from the total expenses.** Three formulas were tried on
the companies that do report a gross profit, against it:

| Formula | Companies | Within 1 % | Within 5 % | Within 20 % |
|---|---|---|---|---|
| revenue − (`CostsAndExpenses` − SG&A − R&D) | 72 | 8 % | 22 % | 46 % |
| `OperatingIncomeLoss` + SG&A + R&D | 241 | 21 % | 39 % | 66 % |
| the same + depreciation and amortization | 241 | 15 % | 31 % | 69 % |

A signal ranking companies on figures this far off for a third of them, next
to reported ones, would rank the formula. A consumer should exclude the
financial companies and say it ranks about 72 % of the others.

### Costs split by product (#92)

`sec-split-costs` reads the 10-K's own XBRL, where the figures by product or
line of business are, and adds the parts up **only when the filing's income
statement proves the sum**: the parts must equal the total of the costs less
its other lines, to the rounding, and every other line must come after the
gross profit (SG&A, research, depreciation, one-off charges, interest). The
rules and their limits are the docstring of
`src/data_ingest/sources/sec_split_costs.py`; the result, or the reason of the
refusal, is `fundamentals.sec_split_costs`, one row per 10-K and fiscal year.

The list of the 46 companies counted on 2026-12-19 was not kept. Rebuilt on
2026-12-27 from the latest 10-K of today's members with the same criterion, it
has 49: 48 non-financial ones, and Fiserv, which GICS calls financial. **35 are
verified, 14 refused.**

Verified, on the latest 10-K (in millions of dollars; "10-Ks" is the number of
10-Ks whose own fiscal year is verified):

| Ticker | Fiscal year | Cost of revenue | 10-Ks | Sum |
|---|---|---|---|---|
| AMT | 2025-12-31 | 2,748 | 7 | DirectCostsOfLeasedAndRentedPropertyOrEquipment + CostOfGoodsAndServicesSold[Service] |
| BKR | 2025-12-31 | 21,189 | 8 | CostOfGoodsAndServicesSold[Product + Service] |
| CARR | 2025-12-31 | 16,123 | 5 | CostOfGoodsAndServicesSold[Product + Service] |
| CDNS | 2025-12-31 | 722 | 6 | CostOfGoodsAndServicesSold[Productandmaintenance + TechnologyService] |
| CHRW | 2025-12-31 | 13,503 | 8 | CostOfGoodsAndServicesSold[Sourcing + TransportationCustomersFreight] |
| CRL | 2025-12-27 | 2,692 | 8 | CostOfGoodsAndServicesSold[Product + Service] |
| DIS | 2026-10-03 | 63,430 | 7 | CostOfGoodsAndServicesSold[Product + Service] |
| FISV | 2025-12-31 | 8,612 | 7 | CostOfGoodsAndServicesSold[ProcessingAndServices + Product] |
| GD | 2025-12-31 | 44,599 | 6 | CostOfGoodsAndServicesSold[Product + Service] |
| HAL | 2025-12-31 | 18,700 | 8 | CostOfGoodsAndServicesSold[Product + Service] |
| HII | 2025-12-31 | 10,899 | 8 | CostOfGoodsAndServicesSold[Product + Service] |
| HPE | 2026-10-31 | 28,596 | 8 | CostOfGoodsAndServicesSold[Product + Service] |
| HST | 2025-12-31 | 4,364 | 6 | CostOfGoodsAndServicesSold[OtherPropertyLevelExpenses + FoodAndBeverage + HotelOther + ManagementService + Occupancy + ProductAndServiceOther] |
| INTU | 2026-07-31 | 4,253 | 9 | CostOfGoodsAndServicesSold[ProductAndOther + Service] + CostOfGoodsAndServicesSoldAmortization |
| LEN | 2025-11-30 | 30,800 | 6 | CostOfRevenue[LennarFinancialServices + LennarHomebuildingEastCentralWestHoustonandOther + LennarMultifamily + LennarOther] |
| LHX | 2026-01-02 | 16,240 | 1 | CostOfGoodsAndServicesSold[Product + Service] |
| LVS | 2025-12-31 | 6,536 | 8 | CostOfRevenue[Mall + Casino + FoodAndBeverage + Occupancy + ProductAndServiceOther] |
| MAR | 2025-12-31 | 20,964 | 8 | CostOfRevenue[OwnedLeasedandOther + Reimbursements] |
| MGM | 2025-12-31 | 9,748 | 6 | CostOfGoodsAndServicesSold[EntertainmentRetailAndOther + Casino + FoodAndBeverage + Occupancy] |
| NOC | 2025-12-31 | 33,641 | 5 | CostOfGoodsAndServicesSold[Product + Service] |
| NVR | 2025-12-31 | 7,953 | 7 | CostOfGoodsAndServicesSold[HomeBuildingSegment] |
| OTIS | 2025-12-31 | 10,061 | 6 | CostOfGoodsAndServicesSold[Product + Service] |
| PHM | 2025-12-31 | 12,739 | 8 | CostOfGoodsAndServicesSold[HomeBuildingSegment] + OtherCostOfOperatingRevenue[FinancialServices] |
| REGN | 2025-12-31 | 2,101 | 8 | CostOfGoodsAndServicesSold[CollaborationandContractManufacturing + Product] |
| RTX | 2025-12-31 | 70,814 | 8 | CostOfGoodsAndServicesSold[Product + Service] |
| RVTY | 2025-12-28 | 1,292 | 6 | CostOfGoodsAndServicesSold[Product + Service] |
| SLB | 2025-12-31 | 29,201 | 9 | CostOfGoodsAndServicesSold[Product + Service] |
| T | 2025-12-31 | 50,820 | 7 | CostOfGoodsAndServicesSold[Product] + OtherCostOfOperatingRevenue |
| TMO | 2025-12-31 | 26,318 | 8 | CostOfGoodsAndServicesSold[Product + Service] |
| TMUS | 2025-12-31 | 32,774 | 6 | CostOfGoodsAndServicesSold[ProductEquipment + Service] |
| TT | 2025-12-31 | 13,612 | 5 | CostOfGoodsAndServicesSold[Product + Service] |
| TXT | 2026-01-03 | 12,104 | 5 | CostOfGoodsAndServicesSold[Product + Service] |
| VZ | 2025-12-31 | 56,765 | 8 | CostOfGoodsAndServicesSold[Product + Service] |
| WDAY | 2026-01-31 | 2,321 | 8 | CostOfGoodsAndServicesSold[ProfessionalServices + SubscriptionServices] |
| WYNN | 2025-12-31 | 4,181 | 7 | CostOfGoodsAndServicesSold[Casino + FoodAndBeverage + Occupancy + EntertainmentRetailAndOther] |

Refused, on the latest 10-K:

| Ticker | Why |
|---|---|
| CMS, DUK, ED, SO, SRE | Fuel and purchased power add up, next to operation and maintenance, or taxes other than income: one cost among several |
| PCG | The parts overlap (4,716 against 3,716 asked for by the statement); operation and maintenance is a separate line anyway |
| APA, DVN, EXE | The cost of the oil and gas bought to be resold, next to the lifting and transport costs of their own |
| WMB | Product costs, next to 2,282 of operating and maintenance expenses |
| GE | Products and services add up, but 2,449 of insurance losses and benefits are a cost of a revenue that is in the total |
| GM | Automotive cost only: GM Financial's 14,295 of expenses are apart, its revenue is in the total |
| DE | Cost of the equipment only: 1,150 of other operating expenses are apart, and its notes show costs of services and depreciation of leased equipment. The 10-Ks for 2018 to 2021 tagged both and are verified |
| SNA | The operating expenses are tagged with one part inside another: the statement cannot be checked |

Three choices to know:

- **AT&T, American Tower, Intuit, PulteGroup and Host** tag a part of their
  cost of revenue under another tag that is one by definition
  (`OtherCostOfOperatingRevenue`...). It is added, and `concept` names it. A sum of
  AT&T's split tag alone would be its equipment only, half of the cost.
- **A captive finance arm** is accepted when what remains apart is interest or
  overheads (Textron, NVR, HPE), refused when it is a cost of its revenue (GM,
  GE).
- **L3Harris** has a cost and no gross profit for 2025: its revenue, too, is
  only split by product, and `sec_facts` has no total.

Checks, on the 517 10-Ks without a total cost that these 49 companies filed
since 2009: 724 sums verified, a year counted once per 10-K that reports it. For
46 fiscal years another filing of the company tags a total: 24 agree within
0.1 % and 31 within 1 %. Ten others differ by 1.5 to 15 %, as a year restated in a
later filing does (their causes were not checked one by one). In the last
five, **the tagged total is the one that is wrong** (next section).

**Before 2018 almost nothing is verified**: the same companies had a tag per
line then (`CasinoExpenses`, `DirectCostsOfHotels`,
`CostOfProductAndMaintenance`), without a dimension, which neither source reads.

What it adds to `share_annual`, in points, for these companies only (a
`--full` run also reads the past members' 10-Ks, not measured):

| Year | 2018 | 2019 | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|---|---|---|---|---|
| COGS | +0.2 | +3.6 | +4.8 | +5.7 | +6.2 | +6.2 | +6.6 | +6.4 | +7.0 |
| Gross profit | +0.2 | +3.4 | +4.4 | +5.5 | +6.2 | +6.2 | +6.6 | +6.4 | +6.8 |

In 2026 COGS goes from 62 to 69 % of the members and the gross profit from 63
to 70 %. On the non-financial members, the gross profit goes from 72 % to about
80 % (33 more of 426), against 83 % if all 46 had been accepted.

### Tagged totals that are a part of the cost

A tag without a dimension should be the total; some filers put it on one line.
They were looked for on 2026-12-27 in the company facts of the 338 members of
today that tag a cost and a revenue (4,241 10-Ks).

**Proved wrong, and corrected** through `sec-split-costs`, which replaces the
tagged figure by the sum the income statement proves:

| Company | What the tag held | 10-Ks |
|---|---|---|
| American Tower | its services (43 million for 2019, instead of 2,217) | all until the one for 2019 |
| Crown Castle | its services (113 million for 2025, instead of 1,105) | all; the gap is only 2 % in the 10-Ks for 2022 to 2024. Not fixed: 2024 in the 10-K for 2024, whose equation does not hold (its 10-K for 2025 gives it) |
| Regeneron | its contract manufacturing (403 million for 2019, instead of 765) | 2018 and 2019 in the 10-K for 2020 |

**Not read: the tag is one cost among several** (#148, 2026-12-27). 45
companies that tag no gross profit have, in at least one 10-K, more than a
fifth of the cost left unexplained by the usual overheads. The latest such
10-K of each was opened. American Tower and Crown Castle are two of them. For
about half the rest is overheads under another name (Amazon, Kroger, Expedia,
Gilead) and the cost stands. For the 18 below it is a cost of what is sold, so
the gross profit computed was too high, and the statement does not prove a
whole. `PARTIAL_COSTS` stops reading their tag, as `sec-split-costs` refuses
the same costs when they are split. A filing that tags its own `GrossProfit`
keeps it, and its cost too if the two make up its revenue (CVS in its older
filings). They do not in Coventry's 10-Qs of November 2012 and May 2013, nor in
NiSource's 10-Ks for 2017 to 2019, where the `GrossProfit` tag is on the total
revenue: that gross profit is wrong and stays.

| Left out of the tagged cost | Companies |
|---|---|
| Operations and maintenance, or fuel | AEP, Alliant, CenterPoint (a cost of 4 million for a revenue of 9,357), Duke, NiSource, Pinnacle West, PSEG, WEC |
| Operating or production costs | Chevron, EQT, Kinder Morgan, Williams (2010-2013) |
| Medical claims, insurance losses | CVS, GE |
| Franchise advertising | Yum, from 2018 |
| Royalties | Hasbro |
| Operations and support | Airbnb, Uber |

The line left out is there in every year concerned: in the company facts for
15 of them (for some 10-Qs of CVS and Kinder Morgan it has another tag), in
each 10-K for GE (2009 to 2020), Uber and Airbnb, which use tags of their own.
The last three rows are the debatable ones: some would call these lines
overheads. Fifteen of the 18 lose the gross profit of their latest year (Duke,
GE and Williams had none), about 3 points of the 2026 coverage given above,
which was measured before. On the server on 2026-12-28, after this change and
the full load of the split costs, 343 of the 503 members have a gross profit
(68.2 %), 336 an annual one (66.8 %).

### One tag per cost line (#156)

Four members, and four past ones (below), tagged the lines of their cost of
revenue apart, most in their older filings only, and the order of preference
read one line only. `COMPANY_COSTS` gives
them rules of their own, up to the last period concerned if there is one, for the 10-Qs as for
the 10-Ks. The tags only they need are stored for them alone
(`COMPANY_CONCEPTS` of `sec-fundamentals`). When one of the lines is not
tagged there is no row, rather than a part of the cost.

| Company | Until | Cost of revenue | Last fiscal year: before, now (millions) |
|---|---|---|---|
| C.H. Robinson | 2018-03-31 | all its costs less personnel and other overheads | 2017: 1,244, 12,501 |
| Cadence | 2012-12-29 | products + services + maintenance | 2012: 73, 191 |
| IQVIA | 2017-12-31 | services + reimbursed expenses, which are in its revenue | 2017: 4,622, 6,301 |
| SBA | 2012-12-31 | `CostOfGoodsAndServicesSold` before `CostOfRevenue` (0.2 million); towers + services in the filings before mid-2011 | 2012: 0.2, 280 |

C.H. Robinson's purchased transportation has a tag of its own, which the
company facts API leaves out, hence the difference: its statement has four
lines of costs. It equals the revenue net of transportation and products the
company publishes for 2014 to 2017, and, for 2025, the split cost its 10-K
proves (13,503). It is not derived for the filings that do not tag the cost of
the products, from August 2018: its 10-Qs of August and November 2018 tag the net
revenue as `Revenues` (574 for 3,710), which #160 corrects ([below](#a-revenue-tag-on-a-part-of-the-revenue-160)). The later filings that repeat 2016 to early 2018 have the right revenue
and no cost from this rule: their annual figures are left to the split costs.

Checked on 2026-12-28 on the company facts of the four: 300 costs and as many
gross profits change, none appears or disappears, and no other item moves. For
Cadence, IQVIA and SBA, revenue less this cost and the other tagged lines gives
the operating income of every fiscal year, except Cadence's 2008, where some
50 million of 2,612 is left without a tag.

**Past members** (2026-12-28). The same search on the 323 companies that left the
index and have annual figures: 226 have a cost and a revenue. Some 2,400 fiscal
years could be judged (a 10-K repeats two or three) that tag no gross profit; 35
companies have more than a fifth of the cost left unexplained in at least one. They were read in the company facts, not in the 10-Ks. Twenty are
overheads or one-off charges under another name, and the cost stands (Celgene,
Cerner, Nielsen, Tripadvisor...). The other 15 had one cost among several of
what they sell:

| Company | Tagged alone, or first | Now |
|---|---|---|
| DISH | satellites and transmission (1,456 million for 2016, instead of 10,504); from November 2020, all but the equipment | the lines added up; no row in the filings from November 2018 to August 2020, which do not tag the subscribers' costs |
| International Game Technology (old) | products (382 million for fiscal 2014, instead of 844) | the lines added up |
| Sprint | services, from the 10-K of fiscal 2017 (7,861 million for fiscal 2016, instead of 14,938) | the two lines added up, else no row |
| Frontier | network access, until March 2021 (975 million for 2020; its 10-K for 2022 gives 2,701) | no row until then, 2020 in the 10-K for 2022 included |
| Coventry, WellCare | all but the medical claims | `PARTIAL_COSTS` |
| AGL Resources, El Paso, Integrys | all but operation and maintenance | `PARTIAL_COSTS` |
| Murphy Oil, Noble, Range | all but the operating costs of the wells | `PARTIAL_COSTS` |
| Alpha Natural Resources | all but freight, and the cost of other revenues | `PARTIAL_COSTS` |
| Wyndham Destinations | all but the operating expenses | `PARTIAL_COSTS` |
| Leucadia (Jefferies) | from 2013, all but the compensation of the investment bank | `PARTIAL_COSTS`; debatable, like Airbnb and Uber |

Of these 15, 865 costs disappear, all but six with their gross profits, over 10-Ks and
10-Qs; 225 costs and 210 gross profits of DISH and IGT change; no other item
moves. Alliance Data stays as it is, though its provision for loan losses could
count as a cost.

### A revenue tag on a part of the revenue (#160)

A few filings put `Revenues` on a segment, the parent alone, related parties or
zero, and the total on a later tag. The later tag is read where the filing shows
that it is the total, and only if it is the larger:

1. it equals `CostsAndExpenses + OperatingIncomeLoss`, or a cost of revenue plus
   `GrossProfit`, within 1 %, and is closer to it than the first tag, which misses it by more
   than 0.1 % (a small gain in the operating income can make a wrong tag match:
   Coterra, 2024); or
2. nothing of the kind holds for the first tag, which is below a cost, the
   operating income or the net income, and below half the later tag. The half
   keeps the loss-makers, whose revenue may be just under their cost (Leucadia,
   June 2012, the only such case found). This shows that the first tag is wrong,
   not that the later one is the total: every case was looked at.

Four companies need a rule of their own (`COMPANY_REVENUES`), because their
filings do not all prove it. J.C. Penney and Targa: the larger tag is the total.
Zions: the same, and no row in the filings since November 2024, which tag only
the fees (639 million for 2024, without the interest). General Electric: neither
tag is the total in the quarters its 10-Ks for 2010, 2012 and 2016 give (2,771 and
28,150 million for the second quarter of 2016, 33,494 in the 10-Q), so no row;
the `GrossProfit` they tag for these quarters stays, and seems to be the
industrial businesses' only.

Measured on 2026-12-28 on the company facts of the 826 companies in the index
since 2009: 554 revenues of 38 companies change (240 in 10-Ks), all upwards, 415
of them by more than 5 %; 54 disappear (General Electric 24, Zions 30); 182 gross
profits change, of which 98 were negative and none is now. Procter & Gamble's
10-K for 2014 read 29,400 million for 83,062, Dow's and Eaton's zero. C.H.
Robinson's two 10-Qs of 2018 have their gross revenue.

Not corrected: a filing where no tag read holds the total (Avalonbay, Duke
Realty, UDR, HollyFrontier, DXC), or where nothing tells which figure
is the total (BlackRock, 2022 to 2024). Many of the other gaps between two
revenue tags are no error: excise taxes (Philip Morris, Brown-Forman), interest
(American Express, Interactive Brokers), derivatives (EQT, Williams).

A `GrossProfit` tag is read as it is, even where it is wrong: International Game
Technology's 10-K of November 2012 (81 million for fiscal 2012, for some 1,238)
and NiSource's 10-Ks for 2017 to 2019 (the total revenue).

### What the search does not find

It finds the large cases, not a line that is 10 % too low. It cannot
judge a year with neither an operating income nor a total of the costs (33
members, 17 of them for every year, and 31 past members).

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
