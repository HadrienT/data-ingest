from data_ingest.sources.dividend_yields import DividendYields
from data_ingest.sources.options_chain import DEFAULT_TICKERS


def test_tracks_the_same_universe_as_options_chain_snapshot():
    # By construction (import, not a duplicated list) -- this source exists
    # to serve the vol-surface pipeline's need for a dividend yield on
    # exactly the tickers it already builds an option chain for.
    # The index options are the exception: their forward is their parity's.
    assert DividendYields().tickers() == [t for t in DEFAULT_TICKERS if not t.startswith("^")]
    assert "SPY" in DividendYields().tickers() and "^SPX" not in DividendYields().tickers()


def test_table_shape():
    table = DividendYields.table
    assert table.qualified == "prices.dividend_yields"
    assert table.primary_key == ("date", "ticker")


def test_a_missing_or_implausible_yield_is_no_row(monkeypatch):
    from data_ingest.sources import dividend_yields as mod

    infos = {"A": {"trailingAnnualDividendYield": 0.012}, "B": {}, "C": {"trailingAnnualDividendYield": 0.9}}
    monkeypatch.setattr(mod.yf, "Ticker", lambda t: type("T", (), {"info": infos[t]})())
    assert mod._fetch_one_yield("A") == 0.012
    assert mod._fetch_one_yield("B") is None
    assert mod._fetch_one_yield("C") is None
