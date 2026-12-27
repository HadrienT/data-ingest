"""fundamentals-items and fundamentals-item-coverage on synthetic XBRL facts:
the order of preference of each item, no row (never a zero) when no tag is
there, one row per filing, and the point-in-time coverage of the index."""

from datetime import date

import pandas as pd
import pytest

from data_ingest.sources.fundamentals_item_coverage import (
    FRESH_DAYS, FundamentalsItemCoverage, compute_coverage, measure_days,
)
from data_ingest.sources.fundamentals_items import (
    ITEMS, SPLIT_COLUMNS, FundamentalsItems, compute_items, concepts_read,
)
from data_ingest.sources.sec_fundamentals import CONCEPTS

FY_END = date(2023, 12, 31)


def fact(concept, value, end=FY_END, days=0, accession="acc-1", filed=date(2024, 2, 20),
         unit="USD", form="10-K", cik=1):
    start = None if days == 0 else end - pd.Timedelta(days=days)
    return {
        "cik": cik, "tickers": "ABC", "concept": concept, "unit": unit,
        "period_start": start, "period_end": end, "duration_days": days, "value": float(value),
        "fiscal_year": 2023, "fiscal_period": "FY", "form": form, "filed": filed, "accession": accession,
    }


def items_of(*facts):
    return compute_items(pd.DataFrame(list(facts)))


def one(frame, item, **where):
    rows = frame[frame["item"] == item]
    for column, value in where.items():
        rows = rows[rows[column] == value]
    assert len(rows) == 1, rows
    return rows.iloc[0]


def test_book_equity_is_seq_plus_deferred_taxes_minus_preferred():
    out = items_of(
        fact("StockholdersEquity", 1000),
        fact("DeferredIncomeTaxLiabilitiesNet", 80),
        fact("AccumulatedDeferredInvestmentTaxCredit", 5),
        fact("PreferredStockValue", 30),
        fact("PreferredStockLiquidationPreferenceValue", 50),  # preferred over the par value
    )
    be = one(out, "book_equity")
    assert be["value"] == 1000 + 80 + 5 - 50
    assert be["concept"] == ("StockholdersEquity + DeferredIncomeTaxLiabilitiesNet"
                             " + AccumulatedDeferredInvestmentTaxCredit - PreferredStockLiquidationPreferenceValue")
    assert one(out, "deferred_taxes")["value"] == 85
    assert one(out, "preferred_stock")["concept"] == "PreferredStockLiquidationPreferenceValue"
    assert pd.isna(be["period_start"]) and be["duration_days"] == 0


def test_book_equity_counts_missing_components_as_zero_but_writes_no_component_row():
    out = items_of(fact("StockholdersEquity", 1000))
    assert one(out, "book_equity")["value"] == 1000
    assert one(out, "book_equity")["concept"] == "StockholdersEquity"
    assert not out["item"].isin(["deferred_taxes", "preferred_stock"]).any()


def test_no_book_equity_without_stockholders_equity():
    out = items_of(fact("DeferredIncomeTaxLiabilitiesNet", 80), fact("PreferredStockValue", 30))
    assert set(out["item"]) == {"deferred_taxes", "preferred_stock"}


def test_stockholders_equity_fallbacks():
    nci = items_of(
        fact("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", 1100),
        fact("MinorityInterest", 100),
        fact("Assets", 5000), fact("Liabilities", 3800),
    )
    assert one(nci, "stockholders_equity")["value"] == 1000
    assert one(nci, "stockholders_equity")["concept"] == (
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest - MinorityInterest")
    al = items_of(fact("Assets", 5000), fact("Liabilities", 3800))
    assert one(al, "stockholders_equity")["value"] == 1200
    # A formula needs every one of its terms: Assets alone gives nothing.
    assert "stockholders_equity" not in set(items_of(fact("Assets", 5000))["item"])


def test_revenue_order_of_preference_and_flows_keep_their_duration():
    out = items_of(
        fact("RevenueFromContractWithCustomerExcludingAssessedTax", 900, days=364),
        fact("Revenues", 950, days=364),
        fact("RevenueFromContractWithCustomerExcludingAssessedTax", 240, days=91),
    )
    year = one(out, "revenue", duration_days=364)
    assert (year["value"], year["concept"]) == (950, "Revenues")
    assert year["period_start"] == FY_END - pd.Timedelta(days=364)
    quarter = one(out, "revenue", duration_days=91)
    assert (quarter["value"], quarter["concept"]) == (240, "RevenueFromContractWithCustomerExcludingAssessedTax")


def test_split_sales_are_added():
    out = items_of(fact("SalesRevenueGoodsNet", 700, days=364), fact("SalesRevenueServicesNet", 200, days=364))
    assert one(out, "revenue")["value"] == 900
    assert one(out, "revenue")["concept"] == "SalesRevenueGoodsNet + SalesRevenueServicesNet"


def test_gross_profit_prefers_the_tag_then_revenue_minus_cogs():
    tagged = items_of(fact("Revenues", 1000, days=364), fact("CostOfRevenue", 600, days=364),
                      fact("GrossProfit", 410, days=364))
    assert one(tagged, "gross_profit")["value"] == 410
    computed = items_of(fact("Revenues", 1000, days=364), fact("CostOfRevenue", 600, days=364),
                        fact("CostOfGoodsAndServicesSold", 550, days=364))
    gp = one(computed, "gross_profit")
    assert (gp["value"], gp["concept"]) == (400, "Revenues - CostOfRevenue")
    assert one(computed, "cost_of_goods_sold")["concept"] == "CostOfRevenue"
    # No cost of goods sold (a bank): no gross profit, not the revenue.
    assert "gross_profit" not in set(items_of(fact("Revenues", 1000, days=364))["item"])


def test_missing_items_have_no_row_and_a_tagged_zero_is_kept():
    out = items_of(fact("NetIncomeLoss", 50, days=364), fact("PreferredStockValue", 0))
    assert "dividends" not in set(out["item"])
    assert one(out, "preferred_stock")["value"] == 0
    assert not out["value"].isna().any()


def test_net_income_and_dividends_fallbacks():
    out = items_of(fact("ProfitLoss", 60, days=364), fact("NetIncomeLossAvailableToCommonStockholdersBasic", 55, days=364),
                   fact("PaymentsOfDividends", 20, days=364), fact("DividendsCommonStock", 21, days=364))
    assert one(out, "net_income")["concept"] == "NetIncomeLossAvailableToCommonStockholdersBasic"
    assert one(out, "dividends")["concept"] == "PaymentsOfDividends"


def test_debt_items():
    out = items_of(fact("LongTermDebtNoncurrent", 300), fact("LongTermDebtCurrent", 40),
                   fact("ShortTermBorrowings", 10), fact("DebtLongtermAndShorttermCombinedAmount", 999))
    assert one(out, "debt_current")["value"] == 50
    assert one(out, "debt_long_term")["value"] == 300
    total = one(out, "debt_total")
    assert total["value"] == 350
    assert total["concept"] == "LongTermDebtNoncurrent + LongTermDebtCurrent + ShortTermBorrowings"
    # DebtCurrent is the total current debt: its parts are not added to it.
    assert one(items_of(fact("DebtCurrent", 45), fact("ShortTermBorrowings", 10)), "debt_current")["value"] == 45
    # Commercial paper only without short-term borrowings, which include it.
    assert one(items_of(fact("CommercialPaper", 7), fact("ShortTermBorrowings", 10)), "debt_current")["value"] == 10
    assert one(items_of(fact("CommercialPaper", 7)), "debt_current")["value"] == 7
    assert one(items_of(fact("CommercialPaper", 7), fact("LongTermDebtCurrent", 40)), "debt_current")["value"] == 47
    # Long-term only: the total is it (missing current debt counts as zero).
    assert one(items_of(fact("LongTermDebtNoncurrent", 300)), "debt_total")["value"] == 300
    # Neither component: the combined footnote figure.
    combined = one(items_of(fact("DebtLongtermAndShorttermCombinedAmount", 999)), "debt_total")
    assert combined["concept"] == "DebtLongtermAndShorttermCombinedAmount"
    # LongTermDebt includes the current maturities.
    assert one(items_of(fact("LongTermDebt", 340), fact("LongTermDebtCurrent", 40)), "debt_long_term")["value"] == 300


def test_each_filing_gives_its_own_rows_and_filings_are_not_mixed():
    out = items_of(
        fact("StockholdersEquity", 1000, accession="acc-1", filed=date(2024, 2, 20)),
        # The next 10-K restates the same balance sheet.
        fact("StockholdersEquity", 990, accession="acc-2", filed=date(2025, 2, 20)),
        fact("DeferredIncomeTaxLiabilitiesNet", 80, accession="acc-2", filed=date(2025, 2, 20)),
    )
    be = out[out["item"] == "book_equity"].set_index("accession")
    assert be.loc["acc-1", "value"] == 1000  # acc-2's deferred taxes are not borrowed
    assert be.loc["acc-1", "filed"] == date(2024, 2, 20)
    assert be.loc["acc-2", "value"] == 1070
    assert be.loc["acc-2", "filed"] == date(2025, 2, 20)


def test_instants_and_durations_do_not_cross():
    out = items_of(fact("Revenues", 1000, days=0), fact("Assets", 5000, days=364))
    assert out.empty


def test_only_usd_facts_are_read():
    assert items_of(fact("Assets", 5000, unit="EUR")).empty
    assert compute_items(pd.DataFrame(columns=list(fact("Assets", 1)))).empty


COVER = date(2024, 2, 10)  # the cover page's date, after FY_END


def shares(concept, value, end=COVER, **kw):
    return fact(concept, value, end=end, unit="shares", **kw)


def test_shares_outstanding_prefers_the_cover_page_count():
    out = items_of(
        shares("EntityCommonStockSharesOutstanding", 1000),
        shares("CommonStockSharesOutstanding", 990, end=FY_END),
        shares("CommonStockSharesOutstanding", 950, end=date(2022, 12, 31)),
        fact("Assets", 5000),
    )
    so = one(out, "shares_outstanding")  # one row for the filing, not one per date
    assert (so["value"], so["concept"], so["period_end"]) == (1000, "EntityCommonStockSharesOutstanding", COVER)
    assert so["duration_days"] == 0 and pd.isna(so["period_start"])
    assert so["filed"] == date(2024, 2, 20)
    assert one(out, "total_assets")["value"] == 5000


def test_shares_outstanding_falls_back_to_the_latest_balance_sheet_count():
    out = items_of(
        shares("CommonStockSharesOutstanding", 990, end=FY_END),
        shares("CommonStockSharesOutstanding", 950, end=date(2022, 12, 31)),  # the prior year's column
    )
    so = one(out, "shares_outstanding")
    assert (so["value"], so["concept"], so["period_end"]) == (990, "CommonStockSharesOutstanding", FY_END)


def test_shares_outstanding_takes_the_later_of_two_cover_page_dates():
    out = items_of(shares("EntityCommonStockSharesOutstanding", 980, end=FY_END),
                   shares("EntityCommonStockSharesOutstanding", 1000))
    assert one(out, "shares_outstanding")["period_end"] == COVER


def test_shares_outstanding_is_per_filing_and_absent_without_a_count():
    out = items_of(
        shares("EntityCommonStockSharesOutstanding", 1000, accession="acc-1"),
        shares("CommonStockSharesOutstanding", 1200, end=date(2024, 12, 31), accession="acc-2",
               filed=date(2025, 2, 20)),
        fact("Assets", 5000, accession="acc-3"),
    )
    so = out[out["item"] == "shares_outstanding"].set_index("accession")
    assert so.loc["acc-1", "concept"] == "EntityCommonStockSharesOutstanding"  # acc-2's tag is not borrowed
    assert so.loc["acc-2", "concept"] == "CommonStockSharesOutstanding"
    assert "acc-3" not in so.index  # no count: no row, not a zero
    # A count in another unit, or a share count of a USD concept, is not read.
    assert items_of(fact("EntityCommonStockSharesOutstanding", 1000)).empty
    assert items_of(shares("Assets", 1000)).empty


def test_a_zero_or_future_dated_count_is_not_read():
    out = items_of(shares("EntityCommonStockSharesOutstanding", 0),
                   shares("EntityCommonStockSharesOutstanding", 1000, end=date(2025, 2, 10)),  # after filed
                   shares("CommonStockSharesOutstanding", 990, end=FY_END))
    so = one(out, "shares_outstanding")
    assert (so["value"], so["concept"]) == (990, "CommonStockSharesOutstanding")
    assert items_of(shares("CommonStockSharesOutstanding", 0)).empty


def test_output_matches_the_table():
    out = items_of(fact("Assets", 5000), fact("Revenues", 1000, days=364),
                   shares("EntityCommonStockSharesOutstanding", 1000))
    assert list(out.columns) == FundamentalsItems.table.column_names
    assert set(out["item"]) <= set(ITEMS)
    assert list(out["item"]) == sorted(out["item"], key=ITEMS.index)


def test_sec_fundamentals_stores_every_concept_the_mapping_reads():
    stored = {concept for _, concept in CONCEPTS}
    assert set(concepts_read()) <= stored


def test_source_declarations():
    items, coverage = FundamentalsItems(), FundamentalsItemCoverage()
    assert items.inputs == ("sec-fundamentals", "sec-split-costs")
    assert set(items.table.snapshot_key) <= set(items.table.primary_key)
    assert set(coverage.inputs) == {"fundamentals-items", "sp500-membership"}
    assert coverage.datasets() == []
    with pytest.raises(NotImplementedError):
        items.fetch(None)


# ─────────────────────────────────────────────────────────── coverage ──────

def test_measure_days():
    assert measure_days(2023, date(2025, 6, 3)) == [date(2023, 12, 31), date(2024, 12, 31), date(2025, 6, 3)]


def coverage_row(frame, year, item):
    return frame[(frame["year"] == year) & (frame["item"] == item)].iloc[0]


def test_coverage_is_point_in_time():
    membership = pd.DataFrame([
        {"ticker": "ABC", "date_added": date(2000, 1, 1), "date_removed": None},
        {"ticker": "OLD", "date_added": date(2000, 1, 1), "date_removed": date(2023, 6, 1)},  # left
        {"ticker": "NEW", "date_added": date(2023, 3, 1), "date_removed": None},  # no facts
        {"ticker": "LATE", "date_added": date(2000, 1, 1), "date_removed": None},
    ])
    items = pd.DataFrame([
        # ABC: an annual balance sheet and revenue filed in 2023.
        {"cik": 1, "tickers": "ABC", "item": "book_equity", "period_end": date(2022, 12, 31),
         "duration_days": 0, "form": "10-K", "filed": date(2023, 2, 20)},
        {"cik": 1, "tickers": "ABC", "item": "revenue", "period_end": date(2023, 9, 30),
         "duration_days": 91, "form": "10-Q", "filed": date(2023, 10, 30)},
        # LATE: its 2023 figures were filed in 2024 only.
        {"cik": 2, "tickers": "LATE", "item": "book_equity", "period_end": date(2023, 12, 31),
         "duration_days": 0, "form": "10-K", "filed": date(2024, 2, 1)},
    ])
    out = compute_coverage(membership, items, [date(2022, 12, 31), date(2023, 12, 31), date(2024, 12, 31)])
    assert len(out) == 3 * len(ITEMS)

    y2023 = coverage_row(out, 2023, "book_equity")
    assert y2023["members"] == 3  # ABC, NEW, LATE: OLD left in June
    assert y2023["members_with_facts"] == 2  # NEW has no company in the items
    assert y2023["members_with_item"] == 1  # LATE's figure is not filed yet
    assert y2023["members_with_annual"] == 1
    assert y2023["share"] == pytest.approx(1 / 3)

    revenue = coverage_row(out, 2023, "revenue")
    assert (revenue["members_with_item"], revenue["members_with_annual"]) == (1, 0)  # a quarter only

    y2024 = coverage_row(out, 2024, "book_equity")
    assert y2024["members_with_item"] == 1  # LATE now; ABC's 2022 figure is stale
    assert (date(2024, 12, 31) - date(2022, 12, 31)).days > FRESH_DAYS

    y2022 = coverage_row(out, 2022, "book_equity")
    assert (y2022["members"], y2022["members_with_item"]) == (3, 0)  # ABC, OLD, LATE; nothing filed yet


def test_coverage_follows_the_company_of_the_stay():
    """A past member has the figures of its own company, under whatever symbol,
    and not those of the company that has its symbol today."""
    membership = pd.DataFrame([
        {"ticker": "DOW", "date_added": date(1996, 1, 2), "date_removed": date(2017, 9, 1)},
        {"ticker": "DOW", "date_added": date(2019, 4, 1), "date_removed": None},
        {"ticker": "GONE", "date_added": date(2000, 1, 3), "date_removed": date(2018, 5, 1)},
    ])
    ciks = pd.DataFrame({"ticker": ["DOW", "DOW", "GONE"], "cik": pd.array([29915, 1751788, None], dtype="Int64"),
                         "date_added": membership["date_added"]})

    def book(cik, tickers, year):
        return {"cik": cik, "tickers": tickers, "item": "book_equity", "period_end": date(year - 1, 12, 31),
                "duration_days": 0, "form": "10-K", "filed": date(year, 2, 20)}

    days = [date(2016, 12, 31), date(2020, 12, 31)]
    # Only today's DOW is stored: the past one has no facts.
    today = pd.DataFrame([book(1751788, "DOW", 2016), book(1751788, "DOW", 2020)])
    out = compute_coverage(membership, today, days, ciks)
    assert coverage_row(out, 2016, "book_equity")["members_with_facts"] == 0
    assert coverage_row(out, 2020, "book_equity")["members_with_item"] == 1
    # With the past members fetched, each stay has its own.
    both = pd.concat([today, pd.DataFrame([book(29915, "", 2016)])], ignore_index=True)
    row = coverage_row(compute_coverage(membership, both, days, ciks), 2016, "book_equity")
    assert (row["members"], row["members_with_facts"], row["members_with_annual"]) == (2, 1, 1)


def split(value, accession="acc-1", days=364):
    return [1, accession, FY_END, days, float(value), "CostOfRevenue[srt:ProductOrServiceAxis: A + B]"]


def test_a_verified_split_cost_gives_the_cost_and_the_gross_profit():
    facts = pd.DataFrame([fact("Revenues", 1000, days=364), fact("Revenues", 250, days=91)])
    out = compute_items(facts, pd.DataFrame([split(700)], columns=SPLIT_COLUMNS))
    cost = one(out, "cost_of_goods_sold")
    assert (cost["value"], cost["duration_days"]) == (700, 364)
    assert cost["concept"] == "CostOfRevenue[srt:ProductOrServiceAxis: A + B]"
    profit = one(out, "gross_profit")
    assert (profit["value"], profit["concept"]) == (300, "Revenues - (CostOfRevenue[srt:ProductOrServiceAxis: A + B])")


def test_a_split_cost_replaces_a_total_proved_to_be_a_part():
    # sec-split-costs writes one only then.
    facts = pd.DataFrame([fact("Revenues", 1000, days=364), fact("CostOfServices", 50, days=364)])
    out = compute_items(facts, pd.DataFrame([split(700)], columns=SPLIT_COLUMNS))
    assert one(out, "cost_of_goods_sold")["value"] == 700


CNP, YUM = 1130310, 1041061  # of PARTIAL_COSTS: every year, and from 2018


def of_company(cik, *facts):
    return pd.DataFrame([{**f, "cik": cik} for f in facts])


def test_a_cost_that_is_one_among_several_is_not_read():
    out = compute_items(of_company(CNP, fact("Revenues", 9357, days=364),
                                   fact("CostOfGoodsAndServicesSold", 4, days=364)))
    assert set(out["item"]) == {"revenue"}


def test_the_gross_profit_a_company_tags_itself_keeps_its_cost():
    out = compute_items(of_company(CNP, fact("Revenues", 1000, days=364), fact("CostOfRevenue", 600, days=364),
                                   fact("GrossProfit", 400, days=364)))
    assert one(out, "cost_of_goods_sold")["value"] == 600
    assert one(out, "gross_profit")["concept"] == "GrossProfit"


def test_a_partial_cost_can_start_at_a_date():
    before, after = date(2017, 12, 31), date(2018, 12, 31)
    out = compute_items(of_company(YUM, *(fact(c, v, end=e, days=364) for e in (before, after)
                                          for c, v in (("Revenues", 1000), ("CostOfRevenue", 600)))))
    assert list(out[out["item"] == "gross_profit"]["period_end"]) == [before]


def test_a_proved_split_cost_stands_for_a_company_with_partial_costs():
    facts = of_company(CNP, fact("Revenues", 1000, days=364), fact("CostOfRevenue", 50, days=364))
    out = compute_items(facts, pd.DataFrame([[CNP, *split(700)[1:]]], columns=SPLIT_COLUMNS))
    assert one(out, "cost_of_goods_sold")["value"] == 700


def test_a_split_cost_stays_in_its_filing():
    facts = pd.DataFrame([fact("Revenues", 1000, days=364)])
    out = compute_items(facts, pd.DataFrame([split(700, accession="acc-2")], columns=SPLIT_COLUMNS))
    assert set(out["item"]) == {"revenue"}
