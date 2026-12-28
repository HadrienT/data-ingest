"""index-futures-daily: the contracts asked, their expiries, and which of
Yahoo's rows become settlements."""

from datetime import date

import pandas as pd

from data_ingest.sources._expiries import monthly_expiry, nyse_sessions, third_friday
from data_ingest.sources.index_futures import ROOTS, IndexFuturesDaily, contracts, normalise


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
