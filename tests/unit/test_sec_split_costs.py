"""sec-split-costs on small synthetic filings: a cost of revenue tagged by
product is added up only when the filing's own income statement proves it."""

import io
import zipfile
from datetime import date

import pytest

from data_ingest.sources import sec_split_costs
from data_ingest.sources._xbrl import Fact, FilingXbrl, fetch_filing, parse_calculations, parse_instance
from data_ingest.sources.fundamentals_items import DURATION_ITEMS, SPLIT_COST
from data_ingest.sources.sec_split_costs import COST_TAGS, split_costs

YEAR = (date(2025, 1, 1), date(2025, 12, 31))
PRODUCT = "srt:ProductOrServiceAxis"
SEGMENT = "us-gaap:StatementBusinessSegmentsAxis"
COGS = "us-gaap:CostOfGoodsAndServicesSold"
SGA = "us-gaap:SellingGeneralAndAdministrativeExpense"
TOTAL = "us-gaap:CostsAndExpenses"
INCOME = "us-gaap:OperatingIncomeLoss"
REVENUE = "us-gaap:Revenues"


def fact(concept, value, member=None, axis=PRODUCT, period=YEAR, decimals=0, extra=()):
    dimensions = (((axis, member),) if member else ()) + tuple(extra)
    return Fact(concept, *period, tuple(sorted(dimensions)), float(value), decimals, "USD")


def result(facts, tree, cik=1, **trees):
    out = split_costs(FilingXbrl([fact("us-gaap:NetIncomeLoss", 1), *facts], {"statement": tree, **trees}), cik)
    assert len(out) == 1, out
    return out[0]


STATEMENT = {INCOME: [(REVENUE, 1.0), (TOTAL, -1.0)], TOTAL: [(COGS, 1.0), (SGA, 1.0)]}


def lines(products=600, services=300, sga=50, total=950):
    return [fact(REVENUE, 1000), fact(TOTAL, total), fact(SGA, sga),
            fact(COGS, products, "us-gaap:ProductMember"), fact(COGS, services, "us-gaap:ServiceMember")]


def test_the_parts_are_summed_when_the_statement_proves_it():
    r = result(lines(), STATEMENT)
    assert (r.status, r.value) == ("verified", 900)
    assert r.formula == "CostOfGoodsAndServicesSold[srt:ProductOrServiceAxis: ProductMember + ServiceMember]"
    assert r.check_formula == "CostsAndExpenses - SellingGeneralAndAdministrativeExpense"


def test_an_overlapping_member_refuses_the_sum():
    r = result(lines() + [fact(COGS, 200, "x:EquipmentMember")], STATEMENT)  # a part of the products
    assert (r.status, r.value) == ("not_adding_up", None)
    assert "1100" in r.detail and "900" in r.detail


def test_a_gap_within_the_rounding_is_accepted_and_a_larger_one_is_not():
    # In thousands: five figures, so 2.5 thousand at most.
    def of(products):
        return [fact(c, v * 1000, m, decimals=-3) for c, v, m in (
            (REVENUE, 100_000, None), (TOTAL, 95_000, None), (SGA, 5_000, None),
            (COGS, products, "us-gaap:ProductMember"), (COGS, 30_000, "us-gaap:ServiceMember"))]
    assert result(of(60_002), STATEMENT).value == 90_002_000
    assert result(of(60_003), STATEMENT).status == "not_adding_up"


def test_coarse_rounding_does_not_excuse_a_large_gap():
    facts = [fact(f.concept, f.value, f.dimensions[0][1] if f.dimensions else None, decimals=-2)
             for f in lines(products=610)]
    assert result(facts, STATEMENT).status == "not_adding_up"


@pytest.mark.parametrize("line", [
    "us-gaap:UtilitiesOperatingExpenseMaintenanceAndOperations",  # Southern, Duke, PG&E
    "us-gaap:ResultsOfOperationsProductionOrLiftingCosts",  # Devon, Expand
    "us-gaap:LaborAndRelatedExpense",
    "x:SomethingNobodyHasRead",
])
def test_another_cost_of_what_is_sold_refuses_the_sum(line):
    tree = {**STATEMENT, TOTAL: [*STATEMENT[TOTAL], (line, 1.0)]}
    r = result(lines(total=1000) + [fact(line, 50)], tree)
    assert (r.status, r.value) == ("other_costs", None)
    assert line.removeprefix("us-gaap:") + " = 50" in r.detail
    # Zero, it changes nothing.
    assert result(lines() + [fact(line, 0)], tree).status == "verified"


def test_personnel_is_an_overhead_for_ch_robinson_only():
    line = "us-gaap:LaborAndRelatedExpense"
    tree = {**STATEMENT, TOTAL: [*STATEMENT[TOTAL], (line, 1.0)]}
    assert result(lines(total=1000) + [fact(line, 50)], tree, cik=1043277).status == "verified"


def test_a_cost_above_a_subtotal_is_seen():
    # The equation holds inside the subtotal; the other cost is one level up.
    subtotal, other = "x:EnergyCosts", "us-gaap:OtherCostAndExpenseOperating"
    tree = {INCOME: [(REVENUE, 1.0), (TOTAL, -1.0)], TOTAL: [(subtotal, 1.0), (other, 1.0)], subtotal: [(COGS, 1.0)]}
    facts = [*lines(total=1300), fact(subtotal, 900), fact(other, 400)]
    r = result(facts, tree)
    assert r.status == "other_costs" and "OtherCostAndExpenseOperating = 400" in r.detail


def test_a_subtotal_alone_proves_nothing():
    r = result([*lines(), fact("x:EnergyCosts", 900)], {"x:EnergyCosts": [(COGS, 1.0)]})
    assert (r.status, r.value) == ("partial_statement", None)


def test_a_segment_note_does_not_hide_the_other_cost_of_the_statement():
    other = "us-gaap:OtherCostAndExpenseOperating"
    statement = {**STATEMENT, TOTAL: [*STATEMENT[TOTAL], (other, 1.0)]}
    # The note's own equation holds, without showing the other cost.
    note = {"x:SegmentProfit": [(REVENUE, 1.0), (COGS, -1.0)]}
    facts = lines(total=1000) + [fact(other, 50), fact("x:SegmentProfit", 100)]
    assert result(facts, statement, note=note).status == "other_costs"


def test_a_cost_of_revenue_with_its_own_tag_joins_the_sum():
    other = "us-gaap:OtherCostOfOperatingRevenue"  # AT&T
    tree = {**STATEMENT, TOTAL: [*STATEMENT[TOTAL], (other, 1.0)]}
    r = result(lines(total=1150) + [fact(other, 200)], tree)
    assert (r.status, r.value) == ("verified", 1100)
    assert r.formula.endswith("+ OtherCostOfOperatingRevenue")


def test_lines_split_by_segment_are_read_on_the_axis_of_the_cost():
    pretax = "us-gaap:IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic"  # NVR
    tree = {pretax: [(REVENUE, 1.0), (COGS, -1.0), (SGA, -1.0)]}
    facts = [fact(REVENUE, 1000), fact(pretax, 80), fact(COGS, 850, "x:HomesMember", SEGMENT),
             fact(SGA, 50, "x:HomesMember", SEGMENT), fact(SGA, 20, "x:MortgageMember", SEGMENT),
             fact(SGA, 7, "country:US", "srt:StatementGeographicalAxis")]
    assert result(facts, tree).value == 850


def test_an_overhead_split_by_product_is_a_cost_of_the_product():
    line = "us-gaap:OtherOperatingIncomeExpenseNet"  # Host Hotels' management fees, 2020
    tree = {**STATEMENT, TOTAL: [*STATEMENT[TOTAL], (line, -1.0)]}
    r = result(lines(total=1000) + [fact(line, -50, "us-gaap:ManagementServiceMember")], tree)
    assert r.status == "other_costs"


def test_a_tree_without_the_cost_is_completed():
    facts = [f for f in lines() if f.concept != TOTAL] + [fact(INCOME, 60), fact("us-gaap:OtherOperatingIncome", 10)]
    tree = {INCOME: [(SGA, -1.0), ("us-gaap:OtherOperatingIncome", 1.0)]}  # Huntington Ingalls
    assert result(facts, tree).value == 900
    # Northrop Grumman: no operating income in the tree, a total of the expenses.
    facts = [f for f in lines() if f.concept != TOTAL] + [fact("us-gaap:OperatingExpenses", 950)]
    assert result(facts, {}).value == 900
    facts[-1] = fact("us-gaap:OperatingExpenses", 990)
    assert result(facts, {}).status == "no_equation"


def test_a_year_with_a_total_or_without_a_cost_gives_nothing():
    filing = FilingXbrl([fact("us-gaap:NetIncomeLoss", 1), *lines(), fact(COGS, 900)], {"s": STATEMENT})
    assert split_costs(filing, 1) == []
    no_cost = [f for f in lines() if f.concept != COGS]
    assert split_costs(FilingXbrl(no_cost, {"s": STATEMENT}), 1) == []


def test_a_tagged_total_that_is_one_of_the_parts_is_replaced():
    # Regeneron: 300 is the services' cost, tagged without its dimension too.
    r = result([*lines(), fact(COGS, 300)], STATEMENT)
    assert (r.status, r.value, r.detail) == ("verified", 900, "tagged without a dimension: 300")


def test_a_total_next_to_another_cost_of_revenue_is_completed():
    towers = "us-gaap:DirectCostsOfLeasedAndRentedPropertyOrEquipment"  # Crown Castle
    tree = {**STATEMENT, TOTAL: [*STATEMENT[TOTAL], (towers, 1.0)]}
    r = result([fact(REVENUE, 1000), fact(TOTAL, 650), fact(SGA, 50), fact(COGS, 40), fact(towers, 560)], tree)
    assert (r.status, r.value) == ("verified", 600)


def test_a_tagged_total_stands_when_nothing_is_proved():
    facts = [fact("us-gaap:NetIncomeLoss", 1), *lines(total=1200), fact(COGS, 300)]
    assert split_costs(FilingXbrl(facts, {"s": STATEMENT}), 1) == []


def test_parts_with_two_dimensions_are_not_read():
    note = fact(COGS, 40, "us-gaap:ProductMember", extra=[(SEGMENT, "x:AviationMember")])
    assert result([*lines(), note], STATEMENT).value == 900


def test_the_cost_tags_are_those_of_fundamentals_items():
    mapped = {name for rule in DURATION_ITEMS["cost_of_goods_sold"] for name in rule.plus}
    assert mapped - {SPLIT_COST} == set(COST_TAGS)


# --- the XBRL files ---

INSTANCE = """<?xml version="1.0" encoding="utf-8"?>
<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
      xmlns:us-gaap="http://fasb.org/us-gaap/2025" xmlns:srt="http://fasb.org/srt/2025"
      xmlns:abc="http://abc.com/2025" xmlns:iso4217="http://www.xbrl.org/2003/iso4217">
  <context id="y"><entity><identifier scheme="x">1</identifier></entity>
    <period><startDate>2025-01-01</startDate><endDate>2025-12-31</endDate></period></context>
  <context id="p"><entity><identifier scheme="x">1</identifier><segment>
      <xbrldi:explicitMember dimension="srt:ProductOrServiceAxis">us-gaap:ProductMember</xbrldi:explicitMember>
    </segment></entity>
    <period><startDate>2025-01-01</startDate><endDate>2025-12-31</endDate></period></context>
  <context id="i"><entity><identifier scheme="x">1</identifier></entity>
    <period><instant>2025-12-31</instant></period></context>
  <unit id="usd"><measure>iso4217:USD</measure></unit>
  <us-gaap:CostsAndExpenses contextRef="y" unitRef="usd" decimals="-8">900000000</us-gaap:CostsAndExpenses>
  <us-gaap:CostsAndExpenses contextRef="y" unitRef="usd" decimals="-6">912000000</us-gaap:CostsAndExpenses>
  <us-gaap:CostOfRevenue contextRef="p" unitRef="usd" decimals="-6">700000000</us-gaap:CostOfRevenue>
  <abc:SpecialCharges contextRef="y" unitRef="usd" decimals="INF">12</abc:SpecialCharges>
  <us-gaap:Assets contextRef="i" unitRef="usd" decimals="-6">5000000</us-gaap:Assets>
  <us-gaap:Goodwill contextRef="y" unitRef="usd" decimals="-6"/>
  <us-gaap:TextBlock contextRef="y">words</us-gaap:TextBlock>
</xbrl>"""

LINKBASE = """<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase" xmlns:xlink="http://www.w3.org/1999/xlink">
  <link:calculationLink xlink:role="http://abc.com/role/Income" xlink:type="extended">
    <link:loc xlink:href="us-gaap-2025.xsd#us-gaap_CostsAndExpenses" xlink:label="a"/>
    <link:loc xlink:href="us-gaap-2025.xsd#us-gaap_CostOfRevenue" xlink:label="b"/>
    <link:loc xlink:href="abc-2025.xsd#abc_SpecialCharges" xlink:label="c"/>
    <link:calculationArc xlink:from="a" xlink:to="b" weight="1.0" order="1"/>
    <link:calculationArc xlink:from="a" xlink:to="c" weight="-1.0" order="2"/>
    <link:calculationArc xlink:from="a" xlink:to="c" weight="1.0" order="3" use="prohibited"/>
  </link:calculationLink>
</link:linkbase>"""


def test_the_instance_keeps_the_dimensions_and_the_most_precise_figure():
    facts = {f.concept: f for f in parse_instance(INSTANCE.encode())}
    assert set(facts) == {TOTAL, "us-gaap:CostOfRevenue", "abc:SpecialCharges"}
    assert (facts[TOTAL].value, facts[TOTAL].rounding, facts[TOTAL].unit) == (912e6, 5e5, "USD")
    assert facts["us-gaap:CostOfRevenue"].dimensions == ((PRODUCT, "us-gaap:ProductMember"),)
    assert facts["abc:SpecialCharges"].rounding == 0
    assert (facts[TOTAL].start, facts[TOTAL].end) == YEAR


def test_the_calculation_tree():
    assert parse_calculations(LINKBASE.encode()) == {
        "http://abc.com/role/Income": {TOTAL: [("us-gaap:CostOfRevenue", 1.0), ("abc:SpecialCharges", -1.0)]}}


class _Client:
    """EDGAR with these documents; `asked` keeps the names requested."""

    def __init__(self, documents):
        self.documents, self.asked = documents, []

    def get_bytes(self, url):
        assert "/1/000000000126000001/" in url
        self.asked.append(url.rsplit("/", 1)[1])
        return self.documents.get(self.asked[-1])


def _zip(**files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, content in files.items():
            archive.writestr(name.replace("__", "."), content)
    return out.getvalue()


ACCESSION, ARCHIVE = "0000000001-26-000001", "0000000001-26-000001-xbrl.zip"


def test_a_filing_from_before_inline_xbrl_is_one_request():
    client = _Client({ARCHIVE: _zip(**{"abc__xsd": "<schema/>", "abc__xml": INSTANCE, "abc_cal__xml": LINKBASE})})
    filing = fetch_filing(client, 1, ACCESSION)
    assert len(filing.facts) == 3 and len(filing.trees) == 1
    assert client.asked == [ARCHIVE]


def test_an_inline_filing_takes_the_instance_edgar_extracts():
    # The calculations inside the schema, as some filing agents write them.
    archive = _zip(**{"abc-2025__xsd": LINKBASE, "ex21__htm": "<html/>", "abc-2025x10k__htm": "<ix:header/>"})
    client = _Client({ARCHIVE: archive, "abc-2025x10k_htm.xml": INSTANCE.encode()})
    filing = fetch_filing(client, 1, ACCESSION)
    assert len(filing.facts) == 3 and len(filing.trees) == 1
    assert client.asked == [ARCHIVE, "abc-2025x10k_htm.xml"]


def test_an_instance_named_after_another_page_of_the_report():
    archive = _zip(**{"utx__xsd": LINKBASE, "utx__htm": "<ix:header/>", "utx_d2__htm": "<html/>"})
    client = _Client({ARCHIVE: archive, "utx_d2_htm.xml": INSTANCE.encode()})
    assert len(fetch_filing(client, 1, ACCESSION).facts) == 3


def test_a_filing_without_xbrl():
    assert fetch_filing(_Client({}), 1, ACCESSION) is None


def test_the_reviewed_lists_do_not_overlap():
    below = sec_split_costs.BELOW_GROSS_PROFIT
    assert not below & (sec_split_costs.COSTS | sec_split_costs.REVENUES | sec_split_costs.TOTAL_COSTS)
