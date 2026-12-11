"""Daily crypto bars from Bitstamp's OHLC endpoint: paging, the day in
progress, the days without a trade. The canned bars are BTC/USD's of
December 2026 and August 2011."""

from datetime import date

import pytest

from data_ingest.core.source import Window
from data_ingest.sources import crypto_daily
from data_ingest.sources.crypto_daily import DAY, PAGE, CryptoDaily, bars

#: 2026-12-09, 10 and 11 UTC.
D9, D10, D11 = 1796774400, 1796860800, 1796947200


def bar(ts, close="50430.51", volume="3702.89413053"):
    return {"timestamp": str(ts), "open": "47285.11", "high": "51085.80", "low": "46804.81",
            "close": close, "volume": volume}


class Upstream:
    """Answers like Bitstamp: the bars of `limit` steps from `start`."""

    def __init__(self, stored):
        self.stored = {int(b["timestamp"]): b for b in stored}
        self.asked = []

    def __call__(self, pair, start):
        self.asked.append((pair, start))
        return [b for ts, b in sorted(self.stored.items()) if start <= ts < start + PAGE * DAY]


def test_a_day_is_a_utc_day_and_the_day_in_progress_is_left_out():
    upstream = Upstream([bar(D9), bar(D10, close="46872.81"), bar(D11, close="46743.33")])
    frame = bars("btcusd", date(2026, 12, 9), date(2026, 12, 11), get=upstream)
    assert frame["date"].tolist() == [date(2026, 12, 9), date(2026, 12, 10)]
    assert frame.iloc[1][["venue", "pair", "close"]].tolist() == ["bitstamp", "btcusd", 46872.81]
    assert list(frame.columns) == CryptoDaily.table.column_names


def test_a_day_without_a_trade_has_no_row():
    # Bitstamp fills it with the previous close and a volume of zero.
    upstream = Upstream([bar(D9), bar(D10, volume="0.00000000")])
    frame = bars("btcusd", date(2026, 12, 9), date(2026, 12, 11), get=upstream)
    assert frame["date"].tolist() == [date(2026, 12, 9)]


def test_a_backfill_asks_a_thousand_days_at_a_time_until_today():
    first = 1313625600  # 2011-08-18, BTC/USD's first bar
    upstream = Upstream([bar(first), bar(first + 1500 * DAY), bar(D10)])
    frame = bars("btcusd", date(2011, 8, 1), date(2026, 12, 11), get=upstream)
    assert len(frame) == 3
    starts = [start for _, start in upstream.asked]
    assert all(b - a == PAGE * DAY for a, b in zip(starts, starts[1:]))
    assert starts[-1] < D11 <= starts[-1] + PAGE * DAY


def test_an_empty_page_before_a_pair_existed_is_not_the_end():
    upstream = Upstream([bar(D10)])
    assert len(bars("ethusd", date(2011, 8, 1), date(2026, 12, 11), get=upstream)) == 1


def test_one_pair_failing_does_not_take_the_others(monkeypatch):
    def fake(pair, first, today):
        if pair == "ethusd":
            raise crypto_daily.requests.ConnectionError("down")
        return bars(pair, first, today, get=Upstream([bar(D10)]))

    monkeypatch.setattr(crypto_daily, "bars", fake)
    monkeypatch.setenv("CRYPTO_PAIRS", "btcusd, ETHUSD")
    frame = CryptoDaily().fetch(Window(start=date(2026, 12, 6), end=date(2026, 12, 11)), today=date(2026, 12, 11))
    assert frame["pair"].tolist() == ["btcusd"]

    monkeypatch.setenv("CRYPTO_PAIRS", "ethusd")
    with pytest.raises(RuntimeError, match="every pair failed"):
        CryptoDaily().fetch(Window.recent(), today=date(2026, 12, 11))


def test_the_pairs_default_to_btc_and_eth(monkeypatch):
    monkeypatch.delenv("CRYPTO_PAIRS", raising=False)
    assert crypto_daily.pairs() == ["btcusd", "ethusd"]


@pytest.mark.network
def test_live_bitstamp_btcusd():
    today = date.today()
    frame = bars("btcusd", date(2011, 8, 1), date(2011, 9, 1))
    assert frame["date"].min() == date(2011, 8, 18) and (frame["volume"] > 0).all()
    recent = bars("btcusd", date.fromordinal(today.toordinal() - 5), today)
    assert 1 <= len(recent) <= 5 and recent["date"].max() < today
    assert ((recent["low"] <= recent["close"]) & (recent["close"] <= recent["high"])).all()
