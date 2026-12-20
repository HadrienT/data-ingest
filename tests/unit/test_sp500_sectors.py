"""sp500-sectors: the files cover every stay without a hole and show the
reclassifications, and the script that makes it reads the article's
wikitext, a filing's header and the industry definitions, and dates each
sector without looking ahead."""

import importlib.util
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from data_ingest.core.source import Window
from data_ingest.core.spec import WriteMode
from data_ingest.sources import sp500_membership, sp500_sectors
from data_ingest.sources.sp500_sectors import GICS_FILE, GICS_SECTORS, SIC_FILE, SP500Sectors, load, sectors_on

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("refresh_sp500_sectors", ROOT / "scripts" / "refresh_sp500_sectors.py")
refresh = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(refresh)
Seen = refresh.Seen

#: The GICS file is not in the repository (docs/sources.md, "Terms of use"):
#: these tests run where it has been built, not in the CI.
needs_gics = pytest.mark.skipif(not GICS_FILE.exists(), reason=f"{GICS_FILE} is not published")


@pytest.fixture(scope="module")
def sectors():
    return load()


@pytest.fixture(scope="module")
def stays():
    return sp500_membership.load()


# ────────────────────────────────────────────────────────────────── the files


def test_no_gics_sector_is_in_the_repository():
    """The repository is public: only what comes from the SEC is committed."""
    assert set(sp500_sectors.read(SIC_FILE)["scheme"]) == {"sic"}
    assert not list(SIC_FILE.parent.glob("*gics*"))


def test_without_the_gics_file_the_sic_sectors_are_written_alone(mocker, tmp_path, caplog):
    mocker.patch.object(sp500_sectors, "GICS_FILE", tmp_path / "absent.csv")
    assert set(load()["scheme"]) == {"sic"}
    assert "gics sectors are not written" in caplog.text


@pytest.mark.parametrize("scheme", [pytest.param("gics", marks=needs_gics), "sic"])
def test_the_spells_cover_each_stay_exactly(sectors, stays, scheme):
    """No hole, no overlap, nothing outside the index. A stay missing here
    means refresh_sp500_sectors.py was not run after the membership's."""
    spells = {t: g.sort_values("valid_from") for t, g in sectors[sectors["scheme"] == scheme].groupby("ticker")}
    used = 0
    for stay in stays.itertuples(index=False):
        mine = spells.get(stay.ticker)
        assert mine is not None, f"run scripts/refresh_sp500_sectors.py: no row for {stay.ticker}"
        mine = mine[(mine["valid_from"] >= stay.date_added)
                    & mine["valid_from"].map(lambda d: stay.date_removed is None or d < stay.date_removed)]
        assert len(mine), f"run scripts/refresh_sp500_sectors.py: no row for {stay.ticker} from {stay.date_added}"
        starts, ends = mine["valid_from"].tolist(), mine["valid_to"].tolist()
        assert starts[0] == stay.date_added and ends[-1] == stay.date_removed, stay
        assert ends[:-1] == starts[1:], stay
        used += len(mine)
    assert used == (sectors["scheme"] == scheme).sum()


def test_an_unknown_sector_says_so_and_a_known_one_has_its_source(sectors):
    unknown = sectors["evidence"] == "unknown"
    assert unknown.any()
    assert sectors.loc[unknown, ["sector", "industry", "sic", "source"]].isna().all().all()
    assert sectors.loc[~unknown, ["sector", "source"]].notna().all().all()


@needs_gics
def test_gics_sectors_are_the_structure_s_and_start_with_the_article(sectors):
    unknown = sectors["evidence"] == "unknown"
    assert set(sectors.loc[(sectors["scheme"] == "gics") & ~unknown, "sector"]) == set(GICS_SECTORS)
    # Nothing is carried back before the first revision of the article.
    early = sectors[(sectors["scheme"] == "gics") & (sectors["valid_from"] < date(2007, 3, 6))]
    assert (early["evidence"] == "unknown").sum() > 400
    assert (early.loc[early["evidence"] != "unknown", "valid_from"] >= date(2006, 12, 4)).all()


@needs_gics
@pytest.mark.parametrize("ticker, day, before, after", [
    ("GOOGL", date(2018, 9, 24), "Information Technology", "Communication Services"),
    ("DIS", date(2018, 9, 24), "Consumer Discretionary", "Communication Services"),
    ("T", date(2018, 9, 24), "Telecommunication Services", "Communication Services"),
    ("SPG", date(2016, 9, 19), "Financials", "Real Estate"),
    ("V", date(2023, 3, 20), "Information Technology", "Financials"),
    ("TGT", date(2023, 3, 20), "Consumer Discretionary", "Consumer Staples"),
])
def test_the_revisions_of_the_gics_structure_are_visible(sectors, ticker, day, before, after):
    friday = date.fromordinal(day.toordinal() - 3)
    assert sectors_on(sectors, "gics", friday)[ticker] == before
    assert sectors_on(sectors, "gics", day)[ticker] == after


@needs_gics
def test_a_sector_exists_only_while_the_structure_has_it(sectors):
    for day, gone, come in [(date(2016, 9, 19), None, "Real Estate"),
                            (date(2018, 9, 24), "Telecommunication Services", "Communication Services")]:
        friday = date.fromordinal(day.toordinal() - 3)
        assert come not in sectors_on(sectors, "gics", friday).values()
        assert come in sectors_on(sectors, "gics", day).values()
        assert gone not in sectors_on(sectors, "gics", day).values()


@needs_gics
def test_coverage_of_the_members(sectors, stays):
    """The shares docs/sources.md gives: the sector of nearly every member
    from 2008 on, of all of them from 2011."""
    for year, least in [(2008, 0.96), (2010, 0.99), (2011, 1.0), (2020, 1.0), (2026, 1.0)]:
        day = date(year, 1, 2)
        known = sectors_on(sectors, "gics", day)
        assert set(known) == sp500_membership.members_on(stays, day)
        assert sum(s is not None for s in known.values()) / len(known) >= least, year


@needs_gics
def test_one_symbol_two_companies(sectors):
    """WM was Washington Mutual until 2008 and is Waste Management since; the
    membership knows them as WAMUQ and WM."""
    known = sectors_on(sectors, "gics", date(2008, 6, 2))
    assert known["WAMUQ"] == "Financials" and known["WM"] == "Industrials"


def test_source_contract(sectors):
    source = SP500Sectors()
    frame = source.fetch(Window.recent(0))
    assert source.write_mode is WriteMode.SNAPSHOT
    assert list(frame.columns) == source.table.column_names
    assert not frame.duplicated(list(source.table.primary_key)).any()
    required = [c.name for c in source.table.columns if not c.nullable]
    assert frame[required].notna().all().all()


# ─────────────────────────────────────────────────────────────── the article

PAGE_2007 = """{| class="wikitable"
! Company !! [[Ticker symbol]] !! [[SEC filing]]s !! Industry
|-
|\t[[Waste Management Inc.]]\t || \tWMI\t || \t[http://www.sec.gov/x?CIK=WMI reports]\t || \tEnvironmental & Facilities Services
|}"""
PAGE_2016 = """{| class="wikitable sortable"
! [[Ticker symbol]] !! Security !! [[SEC filing]]s !! [[GICS]] Sector !! GICS Sub Industry
|-
| {{NyseSymbol|BRK.B}} || [[Berkshire Hathaway]] || [http://www.sec.gov/x reports]|| Financials || Multi-Sector Holdings
|-
| {{NyseSymbol|T}} || [[AT&T|AT&T Inc]]<ref>a || b</ref> || [http://www.sec.gov/x reports] || Telecommunications Services || Integrated
|}
{| class="wikitable"
|-
| 2016 || {{NyseSymbol|OLD}} || x || Energy
|}"""
PAGE_2026 = """{| class="wikitable sortable"
|-
![[Ticker symbol|Symbol]]
! Security !! Sector
|-
|| {{NyseSymbol|AOS}}
|| [[A. O. Smith]]
|| Industrials
|| Building Products
|}"""


def test_the_article_is_read_in_each_of_its_layouts():
    assert refresh.members_in(PAGE_2007) == {"WMI": (None, "Environmental & Facilities Services")}
    # The second table (the changes) is not read.
    assert refresh.members_in(PAGE_2016) == {
        "BRK-B": ("Financials", None), "T": ("Telecommunication Services", None)}
    assert refresh.members_in(PAGE_2026) == {"AOS": ("Industrials", None)}
    # In early 2019 the symbol and the name had changed places.
    swapped = PAGE_2026.replace("{{NyseSymbol|AOS}}", "SWAP").replace("[[A. O. Smith]]", "AOS").replace("SWAP", "A. O. Smith")
    assert refresh.members_in(swapped) == {"AOS": ("Industrials", None)}


def test_a_sub_industry_of_2007_has_the_sector_its_members_have_in_2008():
    revisions = [
        (date(2007, 3, 6), "1", {"A": (None, "Steel"), "B": (None, "Steel"), "GONE": (None, "Steel")}),
        (date(2008, 1, 18), "2", {"A": ("Materials", None), "B": ("Materials", None)}),
    ]
    assert refresh.sub_industry_sectors(revisions)["Steel"] == "Materials"
    revisions[1][2]["B"] = ("Energy", None)
    with pytest.raises(RuntimeError, match="two sectors"):
        refresh.sub_industry_sectors(revisions)


def test_the_symbol_of_the_time():
    assert refresh.symbol_on("SPGI", date(2010, 1, 4)) == "MHP"
    assert refresh.symbol_on("SPGI", date(2014, 1, 2)) == "MHFI"
    assert refresh.symbol_on("SPGI", date(2020, 1, 2)) == "SPGI"
    assert refresh.symbol_on("LEHMQ", date(2008, 1, 2)) == "LEH"


# ──────────────────────────────────────────────────────────────── the dating


def spells(start, end, *seen):
    rows = refresh.gics_spells(start, end, [Seen(d, s, "r") for d, s in seen])
    return [(r["valid_from"], r["valid_to"], r["sector"], r["evidence"]) for r in rows]


def test_a_stock_never_seen_is_unknown():
    assert spells(date(1996, 1, 2), date(1999, 1, 4)) == [(date(1996, 1, 2), date(1999, 1, 4), None, "unknown")]


def test_the_first_sector_is_carried_to_the_entry_only_when_it_is_near():
    near = spells(date(2012, 1, 3), None, (date(2012, 1, 9), "Energy"))
    assert near == [(date(2012, 1, 3), None, "Energy", "entry")]
    far = spells(date(2005, 1, 3), None, (date(2007, 3, 6), "Energy"))
    assert far == [(date(2005, 1, 3), date(2007, 3, 6), None, "unknown"), (date(2007, 3, 6), None, "Energy", "first-seen")]


def test_a_revision_of_the_structure_takes_its_own_date_whether_the_article_was_early_or_late():
    it, cs = "Information Technology", "Communication Services"
    for seen_on in (date(2018, 9, 22), date(2018, 11, 5)):
        assert spells(date(2012, 1, 3), None, (date(2012, 1, 3), it), (seen_on, cs)) == [
            (date(2012, 1, 3), date(2018, 9, 24), it, "entry"), (date(2018, 9, 24), None, cs, "gics-revision")]
    # Any other change is dated by the article, so is this one out of season.
    assert spells(date(2012, 1, 3), None, (date(2012, 1, 3), it), (date(2020, 5, 4), cs))[1][0] == date(2020, 5, 4)
    assert spells(date(2012, 1, 3), None, (date(2012, 1, 3), "Energy"), (date(2018, 9, 25), "Utilities"))[1][3] == "first-seen"


def test_a_stock_entered_between_the_revision_and_the_article_has_the_new_sector():
    assert spells(date(2016, 10, 3), None, (date(2016, 10, 5), "Financials"), (date(2016, 11, 2), "Real Estate")) == [
        (date(2016, 10, 3), None, "Real Estate", "gics-revision")]


def test_a_stock_that_left_before_the_revision_keeps_the_old_sector():
    assert spells(date(2012, 1, 3), date(2018, 9, 23), (date(2012, 1, 3), "Information Technology"),
                  (date(2018, 9, 22), "Communication Services")) == [
        (date(2012, 1, 3), date(2018, 9, 23), "Information Technology", "entry")]


def test_a_mistake_that_was_reverted_leaves_no_trace():
    start = date(2012, 1, 3)
    # General Electric, in Energy from March to July 2014.
    assert spells(start, None, (start, "Industrials"), (date(2014, 3, 26), "Energy"), (date(2014, 7, 3), "Industrials")) == [
        (start, None, "Industrials", "entry")]
    # A sector that lasted years before the stock came back is a spell.
    assert len(spells(start, None, (start, "Industrials"), (date(2014, 3, 26), "Energy"), (date(2017, 7, 3), "Industrials"))) == 3
    # Weyerhaeuser, twelve days in Materials between the two.
    assert [s[2] for s in spells(start, None, (start, "Financials"), (date(2016, 10, 21), "Materials"),
                                 (date(2016, 11, 2), "Real Estate"))] == ["Financials", "Real Estate"]


# ──────────────────────────────────────────────────────────────────── SIC

HEADER = """<SEC-HEADER>
ACCESSION NUMBER:\t\t0001770450-20-000012
FILER:

\tCOMPANY DATA:
\t\tCOMPANY CONFORMED NAME:\t\t\tXerox Holdings Corp
\t\tCENTRAL INDEX KEY:\t\t\t0001770450
\t\tSTANDARD INDUSTRIAL CLASSIFICATION:\tCOMPUTER PERIPHERAL EQUIPMENT, NEC [3577]
FILER:

\tCOMPANY DATA:
\t\tCOMPANY CONFORMED NAME:\t\t\tXEROX CORP
\t\tCENTRAL INDEX KEY:\t\t\t0000108772
\t\tSTANDARD INDUSTRIAL CLASSIFICATION:\tSERVICES-BUSINESS SERVICES, NEC [7389]
</SEC-HEADER>"""
SICCODES = """ 1 NoDur  Consumer Nondurables -- Food
          0100-0999
          2000-2399

 6 BusEq  Business Equipment -- Computers
          3570-3579

12 Other  Other -- Mines, Constr, BldMt
"""


def test_the_code_of_each_filer_is_read_from_its_own_block():
    assert refresh.header_sic(HEADER, 1770450) == "3577"
    assert refresh.header_sic(HEADER, 108772) == "7389"
    assert refresh.header_sic(HEADER, 1) is None
    assert refresh.header_sic(HEADER.replace(" [3577]", "").replace("COMPUTER PERIPHERAL EQUIPMENT, NEC", ""), 1770450) is None


def test_industries_from_the_definitions_file():
    ranges = refresh.parse_industries(SICCODES)
    assert ranges == [("NoDur", 100, 999), ("NoDur", 2000, 2399), ("BusEq", 3570, 3579)]
    assert refresh.industry_of("3577", ranges) == "BusEq" and refresh.industry_of("7389", ranges) == "Other"


def test_a_code_holds_from_its_filing_and_is_not_carried_back():
    ranges = refresh.parse_industries(SICCODES)
    seen = [Seen(date(2001, 3, 1), "2000", "a"), Seen(date(2002, 3, 1), "2000", "b"), Seen(date(2003, 3, 1), "3577", "c"),
            Seen(date(2009, 3, 1), "7389", "d")]
    rows = refresh.sic_spells(date(2000, 1, 3), date(2008, 1, 2), seen, ranges, ranges)
    assert [(r["valid_from"], r["valid_to"], r["sic"], r["evidence"], r["source"]) for r in rows] == [
        (date(2000, 1, 3), date(2001, 3, 1), None, "unknown", None),
        (date(2001, 3, 1), date(2003, 3, 1), "2000", "filing", "a"),
        (date(2003, 3, 1), date(2008, 1, 2), "3577", "filing", "c"),
    ]
    # The 10-K filed before the stay is the one in force on its first day.
    rows = refresh.sic_spells(date(2003, 1, 2), None, seen[:2], ranges, ranges)
    assert [(r["valid_from"], r["source"]) for r in rows] == [(date(2003, 1, 2), "b")]


def test_build_gives_both_schemes_to_every_stay():
    ranges = refresh.parse_industries(SICCODES)
    frame = pd.DataFrame([
        {"ticker": "AAA", "date_added": date(2007, 1, 3), "date_removed": None},
        {"ticker": "OLD", "date_added": date(1996, 1, 2), "date_removed": date(1998, 1, 2)},
    ])
    revisions = [(date(2007, 3, 6), "1", {"AAA": (None, "Steel")}), (date(2008, 1, 18), "2", {"AAA": ("Materials", None)})]
    out = refresh.build(frame, {("AAA", date(2007, 1, 3)): 7}, revisions, {7: [Seen(date(2006, 3, 1), "3577", "x")]},
                        ranges, ranges, date(2026, 12, 19))
    assert list(out.columns) == SP500Sectors.table.column_names
    assert out[["scheme", "ticker", "sector", "valid_from"]].values.tolist() == [
        ["gics", "AAA", "Materials", date(2007, 1, 3)], ["gics", "OLD", None, date(1996, 1, 2)],
        ["sic", "AAA", "BusEq", date(2007, 1, 3)], ["sic", "OLD", None, date(1996, 1, 2)]]


def test_a_second_run_finds_the_codes_of_the_first():
    """Without --full the codes come from the file: with no new filing it must
    come out the same."""
    ranges = refresh.parse_industries(SICCODES)
    stays = pd.DataFrame([
        {"ticker": "AAA", "date_added": date(2003, 1, 2), "date_removed": date(2008, 1, 2)},
        {"ticker": "BBB", "date_added": date(2003, 1, 2), "date_removed": None},
    ])
    ciks = {("AAA", date(2003, 1, 2)): 7, ("BBB", date(2003, 1, 2)): 8}
    sics = {7: [Seen(date(2002, 3, 1), "2000", "a"), Seen(date(2005, 3, 1), "3577", "b")], 8: [Seen(date(2004, 3, 1), "7389", "c")]}
    day, article = date(2026, 12, 19), [(date(2008, 1, 18), "2", {"BBB": ("Materials", None)})]
    first = refresh.build(stays, ciks, article, sics, ranges, ranges, day)
    known = refresh.known_sics(first, stays, ciks)
    assert set(known) == {7, 8}
    pd.testing.assert_frame_equal(refresh.build(stays, ciks, article, known, ranges, ranges, day), first)
    # Back in the index: what it filed in between is not in the file.
    stays.loc[2] = ["AAA", date(2015, 1, 2), None]
    ciks["AAA", date(2015, 1, 2)] = 7
    assert set(refresh.known_sics(first, stays, ciks)) == {8}


def test_only_the_new_filings_of_a_known_company_are_read(mocker):
    reads = []
    client = mocker.Mock()
    client.get_text.side_effect = lambda url, first_bytes: reads.append(url) or HEADER
    listing = [(date(2019, 3, 1), "old"), (date(2026, 3, 1), "new")]
    mocker.patch.object(refresh, "annual_reports", side_effect=lambda c, cik, lo, hi: [x for x in listing if lo <= x[0] <= hi])
    spans = {1770450: [(date(2018, 1, 1), date(2026, 12, 19))], 108772: [(date(2018, 1, 1), date(2026, 12, 19))]}
    out = refresh.read_sics(client, spans, {1770450: [Seen(date(2019, 3, 1), "7389", "old")]}, date(2026, 1, 1))
    assert [s.value for s in out[1770450]] == ["7389", "3577"]
    assert len(out[108772]) == 2 and len(reads) == 3
