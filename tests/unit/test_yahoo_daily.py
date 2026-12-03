"""The US daily batch: one Yahoo download a day for sp500-prices and the
three share-book sources, and each taking its own rows out of it."""

from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from data_ingest.core.source import Window
from data_ingest.registry import dag_units, get_source
from data_ingest.sources import _yahoo_daily

TODAY = datetime.now(timezone.utc).date()


def _frame(tickers, days):
    rows = []
    for ticker in tickers:
        for day in days:
            rows.append({"Date": day, "Ticker": ticker, "Open": 10.0, "High": 11.0, "Low": 9.0, "Close": 10.0,
                         "Volume": 100, "Adj Close": 10.0, "Dividends": 0.0, "Stock Splits": 0.0})
    return pd.DataFrame(rows)


@pytest.fixture
def downloads(monkeypatch):
    calls = []
    days = [TODAY - timedelta(days=n) for n in range(40, -1, -1)]

    def fake(tickers, start, end, actions=False):
        calls.append((len(tickers), start, actions))
        served = [d for d in days if d >= date.fromisoformat(start)]
        frame = _frame(["AAPL", "SPY", "^GSPC", "BTC-USD", "^SP500TR"], served)
        # A dividend detached on a day without a quote.
        extra = _frame(["AAPL"], [TODAY - timedelta(days=2)]).assign(
            Open=None, High=None, Low=None, Close=None, Dividends=0.25)
        return pd.concat([frame[frame["Date"] != TODAY - timedelta(days=2)], extra], ignore_index=True)

    monkeypatch.setattr(_yahoo_daily, "download_daily_ohlcv", fake)
    _yahoo_daily._cache.clear()
    yield calls
    _yahoo_daily._cache.clear()


def test_the_four_sources_share_one_download(downloads):
    names = ["sp500-prices", "equity-raw-prices", "equity-dividends", "equity-splits"]
    windows = {"sp500-prices": 5, "equity-raw-prices": 5, "equity-dividends": 30, "equity-splits": 30}
    for name in names:
        source = get_source(name)
        frame = source.fetch(Window(start=TODAY - timedelta(days=windows[name]), end=TODAY))
        assert list(frame.columns) == source.table.column_names
    assert len(downloads) == 1
    count, start, actions = downloads[0]
    assert actions and start == (TODAY - timedelta(days=_yahoo_daily.LOOKBACK_DAYS)).isoformat()
    assert count == len(_yahoo_daily.universe())


def test_an_earlier_start_downloads_again_from_there(downloads):
    _yahoo_daily.download((TODAY - timedelta(days=5)).isoformat())
    _yahoo_daily.download((TODAY - timedelta(days=35)).isoformat())
    _yahoo_daily.download((TODAY - timedelta(days=10)).isoformat())
    assert [start for _, start, _ in downloads] == [
        (TODAY - timedelta(days=30)).isoformat(), (TODAY - timedelta(days=35)).isoformat()]


def test_sp500_prices_takes_its_tickers_and_priced_days_in_its_window(downloads):
    start = TODAY - timedelta(days=5)
    frame = get_source("sp500-prices").fetch(Window(start=start, end=TODAY - timedelta(days=1)))
    assert set(frame["ticker"]) == {"AAPL", "SPY", "^GSPC", "BTC-USD"}  # not the TR index
    assert frame["date"].min() == start and frame["date"].max() == TODAY - timedelta(days=1)
    assert frame["close"].notna().all()  # the dividend-only day is not a bar


def test_the_share_book_keeps_its_universe_and_the_dividend_day(downloads):
    window = Window(start=TODAY - timedelta(days=30), end=TODAY)
    bars = get_source("equity-raw-prices").fetch(window)
    assert "BTC-USD" not in set(bars["ticker"]) and "^GSPC" not in set(bars["ticker"])
    dividends = get_source("equity-dividends").fetch(window)
    assert dividends[["ticker", "ex_date"]].values.tolist() == [["AAPL", TODAY - timedelta(days=2)]]


def test_the_batch_is_one_dag_unit_and_others_stay_alone():
    units = dict(dag_units())
    assert [s.name for s in units["us-daily"]] == [
        "equity-dividends", "equity-raw-prices", "equity-splits", "sp500-prices"]
    assert [s.name for s in units["options-chain-snapshot"]] == ["options-chain-snapshot"]
    assert not {"sp500-prices", "equity-raw-prices"} & set(units)
