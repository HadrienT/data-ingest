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


def test_the_international_equities_are_covered_without_their_indices():
    intl = DividendYields().intl_tickers()
    assert {"SAP.DE", "SIE.DE", "MC.PA", "AZN.L", "7203.T"} <= set(intl)
    assert not any(t.startswith("^") for t in intl)
    assert len(intl) == len(set(intl))


def _history(ticker, days, closes, dividends):
    import pandas as pd
    from datetime import date, timedelta

    last = date(2026, 12, 11)
    rows = [
        {"Date": last - timedelta(days=d), "Ticker": ticker, "Close": c, "Dividends": v}
        for d, c, v in zip(days, closes, dividends)
    ]
    return pd.DataFrame(rows)


def test_an_international_yield_is_a_year_of_dividends_over_the_last_close():
    import math

    import pandas as pd
    from data_ingest.sources.dividend_yields import trailing_yields

    # A London line: dividends and close both in pence, so the ratio holds
    # whatever currency the company pays in. The dividend 370 days back is
    # outside the year; the last session has no close yet (NaN).
    london = _history("AZN.L", [399, 370, 200, 30, 1, 0],
                      [13000.0, 13100.0, 13500.0, 14000.0, 14388.0, math.nan],
                      [0.0, 150.0, 159.5, 79.5, 0.0, 0.0])
    # A dividend detached on a day without a quote still counts.
    paris = _history("MC.PA", [390, 20, 19], [400.0, math.nan, 388.0], [0.0, 13.0, 0.0])
    young = _history("NEW.DE", [100, 0], [10.0, 10.0], [0.0, 0.0])
    none_paid = _history("ZERO.DE", [380, 0], [50.0, 50.0], [0.0, 0.0])
    yields = trailing_yields(pd.concat([london, paris, young, none_paid], ignore_index=True))
    assert yields["AZN.L"] == (159.5 + 79.5) / 14388.0
    assert yields["MC.PA"] == 13.0 / 388.0
    assert yields["ZERO.DE"] == 0.0
    assert "NEW.DE" not in yields  # under a year of history


def test_an_implausible_international_yield_is_no_row():
    from data_ingest.sources.dividend_yields import trailing_yields

    assert trailing_yields(_history("X.L", [380, 10, 0], [100.0, 100.0, 100.0], [0.0, 50.0, 0.0])) == {}
