"""index-futures-daily: the contracts asked, their expiries, and which of
Yahoo's rows become settlements."""

from datetime import date

import pandas as pd
import pytest

from data_ingest.sources._expiries import monthly_expiry, nyse_sessions, third_friday
from data_ingest.sources.index_futures import (
    ROOTS,
    IndexFuturesDaily,
    contracts,
    normalise,
    require_last_session,
)


def test_third_friday_and_holiday_expiries():
    assert third_friday(2026, 12) == date(2026, 12, 18)
    assert monthly_expiry(2026, 12) == date(2026, 12, 18)
    # Good Friday 2025 and Juneteenth 2026 were third Fridays: the day before.
    assert monthly_expiry(2025, 4) == date(2025, 4, 17)
    assert monthly_expiry(2026, 6) == date(2026, 6, 18)
    assert date(2026, 12, 6) not in nyse_sessions(date(2026, 12, 1), date(2026, 12, 10))


def test_contracts_from_the_window_to_four_quarters_ahead():
    listed = contracts(date(2026, 12, 4), date(2026, 12, 11))
    es = sorted(k for k, (root, _, _) in listed.items() if root == "ES")
    assert es == ["ESH27.CME", "ESM27.CME", "ESU27.CME", "ESZ26.CME", "ESZ27.CME"]
    assert {root for root, _, _ in listed.values()} == set(ROOTS)
    assert listed["M2KZ26.CME"] == ("M2K", "M2KZ26", date(2026, 12, 18))


def test_a_contract_expired_before_the_window_is_not_asked():
    listed = contracts(date(2026, 6, 19), date(2026, 6, 22))
    assert "ESM26.CME" not in listed and "ESU26.CME" in listed
    assert contracts(date(2026, 6, 1), date(2026, 6, 22))["ESM26.CME"][2] == date(2026, 6, 18)


def test_normalise_keeps_closed_sessions_until_expiry():
    listed = {"ESZ26.CME": ("ES", "ESZ26", date(2026, 12, 18))}
    raw = pd.DataFrame({
        "Date": [date(2026, 12, 9), date(2026, 12, 10), date(2026, 12, 11), date(2026, 12, 8), date(2026, 12, 21)],
        "Ticker": ["ESZ26.CME", "ESZ26.CME", "ESZ26.CME", "ESZ26.CME", "ESZ26.CME"],
        "Open": [1.0] * 5, "High": [1.0] * 5, "Low": [1.0] * 5,
        "Close": [7264.25, 2675.600098, 7108.75, float("nan"), 7000.0],
        "Volume": [1, 2, 3, 4, 5],
    })
    out = normalise(raw, listed, today=date(2026, 12, 11))
    assert list(out.columns) == IndexFuturesDaily.table.column_names
    # today's bar may still move; a NaN close is no settlement
    assert list(out["date"]) == [date(2026, 12, 9), date(2026, 12, 10)]
    assert list(out["settlement"]) == [7264.25, 2675.6]
    assert set(out["contract"]) == {"ESZ26"} and set(out["root"]) == {"ES"}

    after = normalise(raw.assign(Date=date(2026, 12, 21)), listed, today=date(2026, 12, 22))
    assert after.empty


def test_table_shape():
    table = IndexFuturesDaily.table
    assert table.qualified == "prices.index_futures_daily"
    assert table.primary_key == ("date", "contract")


def test_each_root_has_a_last_day_of_its_own():
    # The whole table keeps its name, which quant-trading reads (#65).
    datasets = {d.name: (d.column, tuple(d.where)) for d in IndexFuturesDaily().datasets()}
    assert datasets == {
        "index-futures-daily": ("date", ()),
        **{f"index-futures-daily:{r}": ("date", (("root", r),)) for r in ROOTS},
    }


def rows_until(last):
    return pd.DataFrame({"date": [date(2026, 12, 24), last]})


def test_a_run_without_the_last_session_fails():
    start, today = date(2026, 12, 16), date(2026, 12, 31)
    require_last_session(rows_until(date(2026, 12, 30)), start, today)
    with pytest.raises(RuntimeError, match="nothing after 2026-12-29, the session of 2026-12-30"):
        require_last_session(rows_until(date(2026, 12, 29)), start, today)
    with pytest.raises(RuntimeError, match="returned nothing, the session of 2026-12-30"):
        require_last_session(pd.DataFrame(columns=["date"]), start, today)


def test_a_holiday_or_a_window_without_a_session_asks_for_nothing_more():
    year_end = rows_until(date(2026, 12, 31))
    require_last_session(year_end, date(2026, 12, 18), date(2027, 1, 2))
    require_last_session(year_end, date(2026, 12, 20), date(2027, 1, 4))
    require_last_session(pd.DataFrame(columns=["date"]), date(2027, 1, 2), date(2027, 1, 4))
    require_last_session(pd.DataFrame(columns=["date"]), date(2027, 1, 4), date(2027, 1, 4))


def test_the_window_is_wide_enough_for_yahoo(monkeypatch):
    """It answered from 24 December but not from 25 December (#164)."""
    from data_ingest.sources import index_futures

    asked = {}

    def nothing(tickers, start, end):
        asked["start"] = start
        return pd.DataFrame()

    monkeypatch.setattr(index_futures, "download_daily_ohlcv", nothing)
    source = IndexFuturesDaily()
    with pytest.raises(RuntimeError, match="is due"):
        source.fetch(source.default_window())
    assert source.lookback_days == 15 and asked
