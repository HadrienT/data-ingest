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
    COMPANY_COSTS, ITEMS, SPLIT_COLUMNS, FundamentalsItems, compute_items, concepts_read,
)
from data_ingest.sources.sec_fundamentals import COMPANY_CONCEPTS, CONCEPTS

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
    of_companies = {concept for concepts in COMPANY_CONCEPTS.values() for _, concept in concepts}
    assert set(concepts_read()) <= stored | of_companies
    assert not stored & of_companies
    for cik, (_, rules) in COMPANY_COSTS.items():
        read = {concept for rule in rules for concept in (*rule.plus, *rule.minus)}
        assert read - stored == {concept for _, concept in COMPANY_CONCEPTS.get(cik, ())}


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
COVENTRY = 1054833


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


@pytest.mark.parametrize("cost, kept", [(600, True), (591, True), (589, False), (50, False)])
def test_a_cost_that_does_not_make_up_the_revenue_with_the_gross_profit_is_not_kept(cost, kept):
    # Coventry's 10-Q of November 2012 tags a gross profit, after the medical claims its cost leaves out.
    out = compute_items(of_company(COVENTRY, fact("Revenues", 1000, days=364), fact("CostOfGoodsSold", cost, days=364),
                                   fact("GrossProfit", 400, days=364)))
    assert ("cost_of_goods_sold" in set(out["item"])) == kept
    assert one(out, "gross_profit")["value"] == 400


@pytest.mark.parametrize("cik", [
    COVENTRY, 1279363, 1066107, 1004155, 916863, 72207, 717423, 315852, 1361658, 1301063,
])
def test_the_past_members_with_a_partial_cost_in_every_year(cik):
    for year in (2009, 2024):
        assert year_of(cik, year, Revenues=100, CostOfGoodsSold=60) == {}


def test_a_partial_cost_can_start_at_a_date():
    before, after = date(2017, 12, 31), date(2018, 12, 31)
    out = compute_items(of_company(YUM, *(fact(c, v, end=e, days=364) for e in (before, after)
                                          for c, v in (("Revenues", 1000), ("CostOfRevenue", 600)))))
    assert list(out[out["item"] == "gross_profit"]["period_end"]) == [before]


def test_the_cost_of_leucadia_is_partial_from_its_purchase_of_jefferies():
    tags = dict(Revenues=100, CostOfGoodsSold=60)
    assert year_of(96223, 2012, **tags)["cost_of_goods_sold"][0] == 60
    assert year_of(96223, date(2013, 3, 31), **tags) == {}


def test_a_proved_split_cost_stands_for_a_company_with_partial_costs():
    facts = of_company(CNP, fact("Revenues", 1000, days=364), fact("CostOfRevenue", 50, days=364))
    out = compute_items(facts, pd.DataFrame([[CNP, *split(700)[1:]]], columns=SPLIT_COLUMNS))
    assert one(out, "cost_of_goods_sold")["value"] == 700


def year_of(cik, end, splits=None, **tags):
    """The cost and the gross profit of a year (its end, or December 31st) of one company, from its tags."""
    end = end if isinstance(end, date) else date(end, 12, 31)
    out = compute_items(of_company(cik, *(fact(c, v, end=end, days=364) for c, v in tags.items())), splits)
    return {item: (row["value"], row["concept"]) for item in ("cost_of_goods_sold", "gross_profit")
            for _, row in out[out["item"] == item].iterrows()}


CHRW, CDNS, IQV, SBAC = 1043277, 813672, 1478242, 1034054
DISH, IGT, SPRINT, FRONTIER = 1001082, 353944, 101830, 20520  # past members


@pytest.mark.parametrize("cik, year, tags, cost, formula", [
    # The figures of the 10-Ks. Robinson's purchased transportation is 11,257, a tag of its own.
    (CHRW, 2017, dict(Revenues=14869, CostOfGoodsSold=1244, CostsAndExpenses=14094, LaborAndRelatedExpense=1180,
                      OtherSellingGeneralAndAdministrativeExpense=413), 12501,
     "CostsAndExpenses - LaborAndRelatedExpense - OtherSellingGeneralAndAdministrativeExpense"),
    # Its 10-Qs name the overheads otherwise.
    (CHRW, 2017, dict(Revenues=14869, CostOfGoodsSold=1244, CostsAndExpenses=14094, LaborAndRelatedExpense=1180,
                      SellingGeneralAndAdministrativeExpense=413), 12501,
     "CostsAndExpenses - LaborAndRelatedExpense - SellingGeneralAndAdministrativeExpense"),
    (CDNS, 2011, dict(SalesRevenueNet=1150, CostOfGoodsSold=70, TechnologyServicesCosts=81,
                      CostOfServicesMaintenanceCosts=44), 195,
     "CostOfGoodsSold + TechnologyServicesCosts + CostOfServicesMaintenanceCosts"),
    (IQV, 2017, dict(Revenues=9739, CostOfServices=4622, CostOfReimbursableExpense=1679), 6301,
     "CostOfServices + CostOfReimbursableExpense"),
    (IQV, 2012, dict(Revenues=1157, CostOfRevenue=859), 859, "CostOfRevenue"),
    (SBAC, 2012, dict(Revenues=954, CostOfRevenue=0.2, CostOfGoodsAndServicesSold=280), 280,
     "CostOfGoodsAndServicesSold"),
    (SBAC, 2010, dict(Revenues=627, CostOfServices=80, DirectCostsOfLeasedAndRentedPropertyOrEquipment=119), 199,
     "CostOfServices + DirectCostsOfLeasedAndRentedPropertyOrEquipment"),
    (DISH, 2016, dict(Revenues=15212, CostOfGoodsAndServicesSold=1456, CostOfGoodsSoldSubscription=8914,
                      OtherCostOfOperatingRevenue=134), 10504,
     "CostOfGoodsAndServicesSold + CostOfGoodsSoldSubscription + OtherCostOfOperatingRevenue"),
    (DISH, 2024, dict(Revenues=14293, CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization=9641,
                      OtherCostOfOperatingRevenue=1331), 10972,
     "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization + OtherCostOfOperatingRevenue"),
    (IGT, 2014, dict(Revenues=2058, CostOfGoodsSold=382, OtherCostOfServices=340,
                     CostOfServicesLicensesAndServices=122), 844,
     "CostOfGoodsSold + OtherCostOfServices + CostOfServicesLicensesAndServices"),
    (IGT, 2013, dict(Revenues=100, CostOfGoodsSold=20, CostOfServices=15, CostOfServicesLicensesAndServices=5), 40,
     "CostOfGoodsSold + CostOfServices + CostOfServicesLicensesAndServices"),
    (IGT, 2010, dict(Revenues=1917, CostOfGoodsSold=398, CostOfServices=432), 830, "CostOfGoodsSold + CostOfServices"),
    (SPRINT, 2012, dict(Revenues=35345, CostOfGoodsAndServicesSold=20841), 20841, "CostOfGoodsAndServicesSold"),
    (SPRINT, 2016, dict(Revenues=33347, CostOfGoodsSold=7077, CostOfServices=7861), 14938,
     "CostOfGoodsSold + CostOfServices"),
])
def test_a_company_that_tagged_its_cost_line_by_line_has_the_whole(cik, year, tags, cost, formula):
    revenue = "SalesRevenueNet" if "SalesRevenueNet" in tags else "Revenues"
    written = f"({formula})" if " " in formula else formula
    assert year_of(cik, year, **tags) == {"cost_of_goods_sold": (cost, formula),
                                          "gross_profit": (tags[revenue] - cost, f"{revenue} - {written}")}


def test_one_line_of_a_cost_is_not_read_alone():
    assert year_of(CHRW, 2017, Revenues=14869, CostOfGoodsSold=1244) == {}
    assert year_of(CDNS, 2011, SalesRevenueNet=1150, CostOfGoodsSold=70, TechnologyServicesCosts=81) == {}
    assert year_of(IQV, 2017, Revenues=9739, CostOfServices=4622) == {}
    # The satellites without the subscribers; the services without the equipment, whatever their tag.
    assert year_of(DISH, 2018, Revenues=13621, CostOfGoodsAndServicesSold=769, OtherCostOfOperatingRevenue=146) == {}
    assert year_of(SPRINT, 2016, Revenues=33347, CostOfServices=7861) == {}
    assert year_of(SPRINT, 2016, Revenues=33347, CostOfRevenue=7861) == {}
    assert year_of(SPRINT, 2017, Revenues=32406, CostOfServices=6801) == {}  # its last period
    assert year_of(SPRINT, 2018, Revenues=33600, CostOfRevenue=6664) == {}
    assert year_of(FRONTIER, 2017, Revenues=9128, CostOfServices=1597) == {}


def test_the_cost_of_robinson_is_not_derived_where_its_revenue_is_the_net_one():
    # Its 10-Qs of August and November 2018 tag 574 as `Revenues`, for 3,710.
    assert year_of(CHRW, 2017, Revenues=574, CostsAndExpenses=3528, LaborAndRelatedExpense=284,
                   OtherSellingGeneralAndAdministrativeExpense=108) == {}


def test_the_rules_of_a_company_stop_at_their_date():
    # SBA's CostOfRevenue is the total later, and the other tag a part of it.
    later = year_of(SBAC, 2019, Revenues=2015, CostOfRevenue=493, CostOfGoodsAndServicesSold=119)
    assert later["cost_of_goods_sold"] == (493, "CostOfRevenue")


@pytest.mark.parametrize("cik, last, first_after, tags, inside, after", [
    (CHRW, date(2018, 3, 31), date(2018, 6, 30),
     dict(CostOfGoodsSold=10, CostsAndExpenses=100, LaborAndRelatedExpense=8,
          OtherSellingGeneralAndAdministrativeExpense=2), 90, 10),
    (CDNS, date(2012, 12, 29), date(2013, 3, 30),
     dict(CostOfGoodsSold=10, TechnologyServicesCosts=11, CostOfServicesMaintenanceCosts=12), 33, 10),
    (IQV, date(2017, 12, 31), date(2018, 3, 31), dict(CostOfServices=10, CostOfReimbursableExpense=5), 15, 10),
    (SBAC, date(2012, 12, 31), date(2013, 3, 31), dict(CostOfRevenue=10, CostOfGoodsAndServicesSold=4), 4, 10),
    (SPRINT, date(2017, 12, 31), date(2018, 3, 31), dict(CostOfGoodsSold=10, CostOfServices=5), 15, None),
    (FRONTIER, date(2021, 3, 31), date(2021, 6, 30), dict(CostOfGoodsAndServicesSold=10), None, 10),
])
def test_the_last_period_of_the_rules_of_a_company(cik, last, first_after, tags, inside, after):
    none = (None, None)
    assert year_of(cik, last, **tags).get("cost_of_goods_sold", none)[0] == inside
    assert year_of(cik, first_after, **tags).get("cost_of_goods_sold", none)[0] == after


def test_a_proved_split_cost_comes_before_the_rules_of_a_company():
    splits = pd.DataFrame([[IQV, "acc-1", date(2017, 12, 31), 364, 70.0, "CostOfRevenue[X: A + B]"]],
                          columns=SPLIT_COLUMNS)
    cost = year_of(IQV, 2017, splits, Revenues=100, CostOfServices=50, CostOfReimbursableExpense=10)
    assert cost["cost_of_goods_sold"] == (70, "CostOfRevenue[X: A + B]")


def test_the_rules_of_a_company_are_its_own():
    other = year_of(1, 2017, Revenues=9739, CostOfServices=4622, CostOfReimbursableExpense=1679)
    assert other["cost_of_goods_sold"] == (4622, "CostOfServices")


def test_the_gross_profit_names_a_sum_of_two_tags_in_brackets():
    out = items_of(fact("Revenues", 1000, days=364), fact("CostOfGoodsSold", 500, days=364),
                   fact("CostOfServices", 100, days=364))
    assert one(out, "gross_profit")["concept"] == "Revenues - (CostOfGoodsSold + CostOfServices)"


def test_a_split_cost_stays_in_its_filing():
    facts = pd.DataFrame([fact("Revenues", 1000, days=364)])
    out = compute_items(facts, pd.DataFrame([split(700, accession="acc-2")], columns=SPLIT_COLUMNS))
    assert set(out["item"]) == {"revenue"}


# ─────────────────────────────── a revenue tag on a part of the revenue (#160) ──────

ASC606 = "RevenueFromContractWithCustomerExcludingAssessedTax"


def revenue_of(**tags):
    row = one(items_of(*(fact(c, v, days=364) for c, v in tags.items())), "revenue")
    return row["value"], row["concept"]


@pytest.mark.parametrize("tags, expected", [
    # C.H. Robinson, 10-Q of August 2018 (a second quarter): the costs and the operating income give the total.
    ({"Revenues": 574, ASC606: 3710, "CostsAndExpenses": 3528, "OperatingIncomeLoss": 182}, (3710, ASC606)),
    # Mohawk: the cost of revenue and the gross profit do; zero, or below, is no revenue.
    (dict(Revenues=-91, SalesRevenueGoodsNet=5788, CostOfGoodsSold=4300, GrossProfit=1488),
     (5788, "SalesRevenueGoodsNet")),
    # Procter & Gamble, 2014: the first tag is below the cost of what is sold.
    (dict(Revenues=29400, SalesRevenueNet=83062, CostOfGoodsSold=42460, NetIncomeLoss=11643),
     (83062, "SalesRevenueNet")),
    # The cost of revenue and the gross profit are enough: the first tag is above every cost and income.
    (dict(Revenues=60, SalesRevenueNet=100, CostOfGoodsSold=40, GrossProfit=60), (100, "SalesRevenueNet")),
    # Within 1 % of the statement, not further.
    (dict(Revenues=150, SalesRevenueNet=1009, CostsAndExpenses=900, OperatingIncomeLoss=100), (1009, "SalesRevenueNet")),
    (dict(Revenues=960, SalesRevenueNet=1011, CostsAndExpenses=900, OperatingIncomeLoss=100), (960, "Revenues")),
    # Boston Scientific, 2013: both are within 1 %, the later one is exact.
    (dict(Revenues=7072, SalesRevenueNet=7143, CostOfGoodsAndServicesSold=2174, GrossProfit=4969),
     (7143, "SalesRevenueNet")),
    # Coterra, 2024: the first tag is the total, a gain of 3 in the operating income hides it.
    ({"Revenues": 5458, ASC606: 5461, "CostsAndExpenses": 4072, "OperatingIncomeLoss": 1389}, (5458, "Revenues")),
    # Just over 0.1 % away, it is not.
    (dict(Revenues=9985, SalesRevenueNet=10000, CostsAndExpenses=9000, OperatingIncomeLoss=1000),
     (10000, "SalesRevenueNet")),
    # Both close, the first closer.
    (dict(Revenues=998, SalesRevenueNet=1003, CostsAndExpenses=900, OperatingIncomeLoss=100), (998, "Revenues")),
    # The total of the statement comes before a larger part, whatever their order.
    ({"Revenues": 10, ASC606: 50, "SalesRevenueNet": 100, "CostsAndExpenses": 70, "OperatingIncomeLoss": 30},
     (100, "SalesRevenueNet")),
    # Below the operating income; below half the later tag, or not.
    (dict(Revenues=49, SalesRevenueNet=100, OperatingIncomeLoss=50), (100, "SalesRevenueNet")),
    (dict(Revenues=51, SalesRevenueNet=100, OperatingIncomeLoss=52), (51, "Revenues")),
    # The statement adds up to the first tag: a net income above it changes nothing.
    (dict(Revenues=40, SalesRevenueNet=100, CostsAndExpenses=30, OperatingIncomeLoss=10, NetIncomeLoss=60),
     (40, "Revenues")),
    # Alaska Air: below the net income.
    (dict(Revenues=0, SalesRevenueNet=5598, NetIncomeLoss=842), (5598, "SalesRevenueNet")),
])
def test_the_total_the_statement_shows_is_read_instead_of_a_part(tags, expected):
    assert revenue_of(**tags) == expected


@pytest.mark.parametrize("tags", [
    # The first tag is the total of the statement.
    dict(Revenues=100, SalesRevenueNet=150, CostsAndExpenses=80, OperatingIncomeLoss=20),
    # Nothing tells which one is the total.
    dict(Revenues=100, SalesRevenueNet=150),
    dict(Revenues=100, SalesRevenueNet=150, CostsAndExpenses=95, OperatingIncomeLoss=20),
    # Never a smaller figure, even the one the gross profit is computed on (Caterpillar's sales).
    dict(Revenues=100, SalesRevenueNet=90, CostOfGoodsSold=60, GrossProfit=30),
    # A loss: a revenue just under its cost is one (Leucadia, June 2012).
    dict(Revenues=1746, SalesRevenueGoodsNet=1914, CostOfGoodsSold=1881, NetIncomeLoss=-197),
    # The later tag does not cover the cost either.
    dict(Revenues=10, SalesRevenueNet=50, CostOfGoodsSold=60),
])
def test_the_first_revenue_tag_stays_without_such_a_proof(tags):
    assert revenue_of(**tags) == (tags["Revenues"], "Revenues")


@pytest.mark.parametrize("cik, end, tags, expected", [
    (1166126, 2019, {"Revenues": 10716, ASC606: 11167}, 11167),  # J.C. Penney
    (1166126, 2012, {"Revenues": 17260}, 17260),
    (1166126, 2018, {"Revenues": 10, ASC606: 50, "SalesRevenueNet": 100}, 100),  # the largest of three
    (1389170, 2016, {"Revenues": 5587, ASC606: 6691}, 6691),  # Targa, then the other way round
    (1389170, 2020, {"Revenues": 8260, ASC606: 6874}, 8260),
    (109380, 2020, {"Revenues": 549, "RevenuesNetOfInterestExpense": 2791}, 2791),  # Zions
    (109380, 2024, {"Revenues": 639, ASC606: 513}, None),
    (109380, 2017, {"Revenues": 639}, 639),
    (109380, date(2018, 3, 31), {"Revenues": 639}, None),
    (40545, date(2016, 6, 30), dict(Revenues=2771, SalesRevenueNet=28150, NetIncomeLoss=2908), None),  # GE: 33,494
    (40545, 2016, dict(Revenues=123693, SalesRevenueNet=113676), 123693),
    (1, 2019, {"Revenues": 10716, ASC606: 11167}, 10716),
])
def test_the_revenue_of_the_companies_known_to_tag_a_part(cik, end, tags, expected):
    end = end if isinstance(end, date) else date(end, 12, 31)
    out = compute_items(of_company(cik, *(fact(c, v, end=end, days=364) for c, v in tags.items())))
    assert list(out[out["item"] == "revenue"]["value"]) == ([] if expected is None else [expected])


def test_the_gross_profit_uses_the_revenue_of_the_statement():
    out = items_of(*(fact(c, v, days=364) for c, v in dict(
        Revenues=29400, SalesRevenueNet=83062, CostOfGoodsSold=42460).items()))
    profit = one(out, "gross_profit")
    assert (profit["value"], profit["concept"]) == (40602, "SalesRevenueNet - CostOfGoodsSold")
