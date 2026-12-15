"""q-factors: the page scraper and the parser on the head and tail of the
two files of the July 2026 release (sample through December 2025), and the
source's contract."""

from datetime import date

import pytest

from data_ingest.core.source import Window
from data_ingest.core.spec import WriteMode
from data_ingest.sources import q_factors as qf
from data_ingest.sources.q_factors import QFactors, file_urls, parse_factors

PAGE = """<html><body>
<a href="/uploads/1/2/2/6/122679606/q5_factors_daily_2025.csv">Daily</a>
<a href="/uploads/1/2/2/6/122679606/q5_factors_weekly_2025.csv">Weekly (calendar)</a>
<a href="/uploads/1/2/2/6/122679606/q5_factors_weekly_w2w_2025.csv">Weekly (Wednesday-to-Wednesday)</a>
<a href="/uploads/1/2/2/6/122679606/q5_factors_monthly_2025.csv">Monthly</a>
<a href="/uploads/1/2/2/6/122679606/q5_factors_annual_2025.csv">Annual</a>
<a href="/uploads/1/2/2/6/122679606/benportf_me_ia_roe_daily_2025.csv">Daily</a>
</body></html>"""

DAILY = """date,R_F,R_MKT,R_ME,R_IA,R_ROE,R_EG
1967-01-03,0.0187,0.0778,0.4891,0.1399,-0.7193,-0.8845
1967-01-04,0.0187,0.1667,-0.3507,-0.0575,-0.2073,-0.0410
2025-12-31,0.0142,-0.7649,0.0247,0.1510,-0.1252,-0.1817
"""

MONTHLY = """year,month,R_F,R_MKT,R_ME,R_IA,R_ROE,R_EG
1967,1,0.3927,8.1879,6.8076,-2.9213,1.8882,-2.5547
1967,2,0.3743,0.7501,1.6269,-0.2950,3.5538,2.1825
2025,12,0.3127,-0.3337,0.0065,0.7384,0.0127,0.5577
"""


def test_the_page_gives_the_daily_and_monthly_files():
    assert file_urls(PAGE) == {
        "daily": "https://global-q.org/uploads/1/2/2/6/122679606/q5_factors_daily_2025.csv",
        "monthly": "https://global-q.org/uploads/1/2/2/6/122679606/q5_factors_monthly_2025.csv",
    }


def test_the_newest_release_on_the_page_wins():
    page = PAGE + PAGE.replace("_2025", "_2026")
    assert all(url.endswith("_2026.csv") for url in file_urls(page).values())


def test_a_page_without_the_files_is_an_error():
    with pytest.raises(ValueError, match="no q5 factor file for daily, monthly"):
        file_urls("<html>moved</html>")


def test_daily_file():
    frame = parse_factors(DAILY, "daily")
    assert list(frame.columns) == ["frequency", "factor", "date", "value"]
    assert len(frame) == 18 and set(frame["frequency"]) == {"daily"}
    first = frame[frame["date"] == date(1967, 1, 3)].set_index("factor")["value"]
    assert first.to_dict() == {"R_F": 0.0187, "R_MKT": 0.0778, "R_ME": 0.4891,
                               "R_IA": 0.1399, "R_ROE": -0.7193, "R_EG": -0.8845}
    assert frame["date"].max() == date(2025, 12, 31)


def test_a_month_is_dated_on_its_last_calendar_day():
    frame = parse_factors(MONTHLY, "monthly")
    assert sorted(set(frame["date"])) == [date(1967, 1, 31), date(1967, 2, 28), date(2025, 12, 31)]
    assert frame.set_index(["date", "factor"]).loc[(date(1967, 2, 28), "R_ROE"), "value"] == 3.5538


def test_a_missing_value_is_a_missing_row():
    text = DAILY.replace("0.1667,", ",")
    frame = parse_factors(text, "daily")
    assert len(frame) == 17
    assert not ((frame["date"] == date(1967, 1, 4)) & (frame["factor"] == "R_MKT")).any()


def test_a_file_that_changed_shape_is_an_error():
    with pytest.raises(ValueError, match="no 'date' column"):
        parse_factors(MONTHLY, "daily")
    with pytest.raises(ValueError, match="no 'year' and 'month'"):
        parse_factors(DAILY, "monthly")


def test_source_contract(mocker):
    mocker.patch.object(qf, "download", return_value={"daily": DAILY, "monthly": MONTHLY})
    source = QFactors()
    frame = source.fetch(Window.recent(0))
    assert source.write_mode is WriteMode.VERSIONED
    assert source.table.schema == "factors"
    assert list(frame.columns) == source.table.column_names
    assert len(frame) == 18 + 18
    assert not frame.duplicated(list(source.table.primary_key)).any()


@pytest.mark.network
def test_the_library_still_serves_the_two_files():
    texts = qf.download()
    daily = parse_factors(texts["daily"], "daily")
    assert len(daily) > 80000 and daily["date"].max() >= date(2025, 12, 31)
    assert daily["value"].abs().max() < 40  # percent, not decimals
    monthly = parse_factors(texts["monthly"], "monthly")
    assert set(monthly["factor"]) == {"R_F", "R_MKT", "R_ME", "R_IA", "R_ROE", "R_EG"}
