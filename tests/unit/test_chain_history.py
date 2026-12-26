"""The option chain history loaders (#51) on small synthetic files in the
vendors' formats: no real quote is committed."""

import shutil
import subprocess
from datetime import date

import numpy as np
import pandas as pd
import pytest

from data_ingest.cli import schedule_label
from data_ingest.core.source import Window
from data_ingest.options import history_checks
from data_ingest.registry import all_sources, dag_units, get_source
from data_ingest.sources import _chain_history as history
from data_ingest.sources.chain_history_github_mirror import ChainHistoryGitHubMirror, parse_mirror
from data_ingest.sources.chain_history_optionsdx import (
    AMBIGUOUS_ROOT, SPX_ROOTS_VERSION, ChainHistoryOptionsDX, monthly_settlement, parse_optionsdx, spx_roots,
)
from data_ingest.sources.chain_history_thetadata import ChainHistoryThetaData
from synthetic_history import theta_line, write_theta

# ---------------------------------------------------------------- ThetaData


def test_thetadata_parse_maps_roots_sides_and_times(tmp_path):
    path = tmp_path / "f.csv.gz"
    write_theta(path, [theta_line("SPXW", "2026-04-17", 7000, "PUT"),
                       theta_line("SPXW", "2026-04-17", 7000, "CALL", traded=False)])
    rows = history.parse_thetadata(path, date(2026, 4, 14))
    assert list(rows["ticker"]) == ["^SPX", "^SPX"]
    assert list(rows["root"]) == ["SPXW", "SPXW"]
    assert list(rows["option_type"]) == ["put", "call"]
    # 17:24 New York in April is 21:24 UTC.
    assert rows["quote_time"].iloc[0] == pd.Timestamp("2026-04-14 21:24:03.613", tz="UTC")
    # An untraded contract has a midnight placeholder: no last trade, no last price.
    assert rows["last_trade_date"].iloc[0] == pd.Timestamp("2026-04-14 19:41:59.471", tz="UTC")
    assert pd.isna(rows["last_trade_date"].iloc[1]) and pd.isna(rows["last_price"].iloc[1])
    assert rows["bid_size"].iloc[0] == 7 and rows["ask_size"].iloc[0] == 4


def test_thetadata_refuses_a_report_of_another_day(tmp_path):
    path = tmp_path / "f.csv.gz"
    write_theta(path, [theta_line("SPY", "2026-04-17", 500, "PUT", day="2026-04-13")])
    with pytest.raises(ValueError, match="created on"):
        history.parse_thetadata(path, date(2026, 4, 14))


def test_thetadata_units_put_spx_and_spxw_of_a_day_together(tmp_path):
    raw = tmp_path / "raw"
    write_theta(raw / "SPX" / "2026-04-14.csv.gz", [theta_line("SPX", "2026-04-17", 7000, "PUT")])
    write_theta(raw / "SPXW" / "2026-04-14.csv.gz", [theta_line("SPXW", "2026-04-17", 7000, "PUT")])
    write_theta(raw / "SPY" / "2026-04-14.csv.gz", [theta_line("SPY", "2026-04-17", 500, "CALL")])
    loader = ChainHistoryThetaData(tmp_path)
    units = list(loader.units())
    assert len(units) == 2
    spx = next(u for u in units if "SPXW" in u.origin)
    frame = history.finish(spx.read(), "thetadata", spx.origin)
    assert sorted(frame["root"]) == ["SPX", "SPXW"] and set(frame["ticker"]) == {"^SPX"}
    # The origin follows the content: a changed file is read again.
    before = spx.origin
    write_theta(raw / "SPX" / "2026-04-14.csv.gz", [theta_line("SPX", "2026-04-17", 7100, "PUT")])
    assert next(u for u in loader.units() if "SPXW" in u.origin).origin != before


# ---------------------------------------------------------------- OptionsDX

ODX_HEADER = ("[QUOTE_UNIXTIME], [QUOTE_READTIME], [QUOTE_DATE], [QUOTE_TIME_HOURS], [UNDERLYING_LAST], "
              "[EXPIRE_DATE], [EXPIRE_UNIX], [DTE], [C_DELTA], [C_GAMMA], [C_VEGA], [C_THETA], [C_RHO], [C_IV], "
              "[C_VOLUME], [C_LAST], [C_SIZE], [C_BID], [C_ASK], [STRIKE], [P_BID], [P_ASK], [P_SIZE], [P_LAST], "
              "[P_DELTA], [P_GAMMA], [P_VEGA], [P_THETA], [P_RHO], [P_IV], [P_VOLUME], [STRIKE_DISTANCE], "
              "[STRIKE_DISTANCE_PCT]")


def odx_line(day, expiry, strike, call=(1.0, 1.2, "2 x 3", 5), put=(0.5, 0.7, "4 x 5", "")):
    c_bid, c_ask, c_size, c_vol = call
    p_bid, p_ask, p_size, p_vol = put
    greeks = ", ".join(["0.1"] * 6)
    return (f"0, {day} 16:00, {day}, 16.000000, 100.0, {expiry}, 0, 1.0, {greeks}, {c_vol}, 0.000000, "
            f"{c_size}, {c_bid}, {c_ask}, {strike}, {p_bid}, {p_ask}, {p_size}, , {greeks}, {p_vol}, 1.0, 0.01")


def odx_text(lines):
    return ("\n".join([ODX_HEADER, *lines]) + "\n").encode()


def test_optionsdx_parse_splits_the_two_sides():
    rows = parse_optionsdx(odx_text([odx_line("2022-06-01", "2022-06-03", 4000.0)]), "spy")
    assert list(rows["option_type"]) == ["call", "put"]
    assert list(rows["root"]) == ["SPY", "SPY"] and list(rows["ticker"]) == ["SPY", "SPY"]
    call, put = rows.iloc[0], rows.iloc[1]
    assert (call["bid_size"], call["ask_size"], call["volume"]) == (2, 3, 5)
    assert (put["bid_size"], put["ask_size"]) == (4, 5) and pd.isna(put["volume"])
    assert pd.isna(put["last_price"])  # empty field: NULL
    assert call["last_price"] == 0.0  # a zero stays a zero
    assert call["underlying_price"] == 100.0
    assert call["quote_time"] == pd.Timestamp("2022-06-01 20:00", tz="UTC")


def test_optionsdx_drops_an_empty_side():
    rows = parse_optionsdx(odx_text([odx_line("2022-06-01", "2022-06-03", 4000.0, put=("", "", "", ""))]), "spy")
    assert list(rows["option_type"]) == ["call"]


def test_monthly_settlement_moves_before_a_holiday():
    assert monthly_settlement(2022, 6) == date(2022, 6, 17)
    # Good Friday 2014-04-18 was the third Friday.
    assert monthly_settlement(2014, 4) == date(2014, 4, 17)


def test_spx_roots_rule():
    quote = date(2012, 6, 1)
    dates = pd.Series([quote] * 4)
    # The monthly dated on its last trading day (Thursday 06-14), a weekly,
    # an end-of-quarter expiry and a non-session date.
    expiries = pd.Series([date(2012, 6, 14), date(2012, 6, 8), date(2012, 6, 29), date(2019, 4, 21)])
    roots, stored = spx_roots(dates, expiries)
    assert list(roots) == ["SPX", "SPXW", "SPXW", AMBIGUOUS_ROOT]
    assert list(stored) == [date(2012, 6, 15), date(2012, 6, 8), date(2012, 6, 29), date(2019, 4, 21)]


def test_spx_roots_third_friday_is_the_am_monthly_before_its_day():
    # 2022-06-17: the AM monthly dated on S, the Thursday SPXW weekly next to it.
    dates = pd.Series([date(2022, 6, 1), date(2022, 6, 1), date(2022, 6, 16), date(2022, 6, 17)])
    expiries = pd.Series([date(2022, 6, 16), date(2022, 6, 17), date(2022, 6, 17), date(2022, 6, 17)])
    roots, stored = spx_roots(dates, expiries)
    # On S itself the AM monthly has settled: the rows stay ambiguous.
    assert list(roots) == ["SPXW", "SPX", "SPX", AMBIGUOUS_ROOT]
    assert list(stored) == [date(2022, 6, 16)] + [date(2022, 6, 17)] * 3
    # A far expiry quoted in the last files: checked on ThetaData's 2023 rows.
    roots, _ = spx_roots(pd.Series([date(2023, 12, 1)]), pd.Series([date(2026, 12, 18)]))
    assert list(roots) == ["SPX"]


@pytest.mark.parametrize("quote, expiry", [
    (date(2017, 6, 1), date(2017, 6, 16)),  # unresolved by the price test
    (date(2022, 4, 1), date(2022, 4, 14)),  # Good Friday: S is a Thursday
    (date(2016, 6, 1), date(2016, 6, 17)),  # before the AM monthly was dated on S
])
def test_spx_roots_third_friday_outside_the_rule_is_ambiguous(quote, expiry):
    roots, stored = spx_roots(pd.Series([quote]), pd.Series([expiry]))
    assert list(roots) == [AMBIGUOUS_ROOT] and list(stored) == [expiry]


def test_spx_roots_thursday_next_to_s_before_2022_is_ambiguous():
    # December 2018: the expiry is dated L on some days, with S listed too.
    dates = pd.Series([date(2018, 12, 3), date(2018, 12, 3)])
    expiries = pd.Series([date(2018, 12, 20), date(2018, 12, 21)])
    roots, _ = spx_roots(dates, expiries)
    assert list(roots) == [AMBIGUOUS_ROOT, AMBIGUOUS_ROOT]


@pytest.mark.skipif(shutil.which("7z") is None, reason="needs the 7z program")
def test_optionsdx_units_read_the_archives(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    (work / "spx_eod_202206.txt").write_bytes(odx_text([
        odx_line("2022-06-01", "2022-06-16", 4000.0), odx_line("2022-06-02", "2022-06-03", 4000.0)]))
    subprocess.run(["7z", "a", "-bd", str(raw / "spx_eod_2022q2-abc.7z"), "spx_eod_202206.txt"], cwd=work,
                   check=True, capture_output=True)
    units = list(ChainHistoryOptionsDX(tmp_path).units())
    assert len(units) == 1 and units[0].first == date(2022, 6, 1) and units[0].last == date(2022, 6, 30)
    frame = history.finish(units[0].read(), "optionsdx", units[0].origin)
    assert len(frame) == 4
    assert set(frame["ticker"]) == {"^SPX"} and set(frame["root"]) == {"SPX", "SPXW"}
    # The SPX files carry the root rule's version: a new rule reloads them.
    assert units[0].origin.endswith(f"+spx-roots-v{SPX_ROOTS_VERSION}")


# ----------------------------------------------------------- GitHub mirror


def mirror_options(days):
    rows = []
    for day in days:
        for kind, letter in (("call", "C"), ("put", "P")):
            rows.append({"contract_id": f"SPY240119{letter}00470000", "symbol": "SPY", "expiration": "2024-01-19",
                         "strike": 470.0, "type": kind, "last": 1.0, "mark": 1.1, "bid": 1.0, "bid_size": 3,
                         "ask": 1.2, "ask_size": 4, "volume": 10, "open_interest": 100, "date": day,
                         "implied_volatility": 0.1, "delta": 0.5, "gamma": 0.1, "theta": -0.1, "vega": 0.1,
                         "rho": 0.1, "in_the_money": 0})
    return pd.DataFrame(rows)


def test_mirror_parse_and_non_session_drop(tmp_path):
    folder = tmp_path / "spy"
    folder.mkdir()
    mirror_options(["2024-01-12", "2024-01-15", "2024-01-16"]).to_parquet(folder / "options_2024.parquet")
    pd.DataFrame({"date": ["2024-01-12", "2024-01-16"], "close": [470.5, 471.5]}).to_parquet(
        folder / "underlying_prices.parquet")
    # A second underlying, read after SPY: each unit keeps its own files.
    other = tmp_path / "qqq"
    other.mkdir()
    qqq = mirror_options(["2024-01-12"])
    qqq["contract_id"] = qqq["contract_id"].str.replace("SPY", "QQQ")
    qqq["symbol"] = "QQQ"
    qqq.to_parquet(other / "options_2024.parquet")
    pd.DataFrame({"date": ["2024-01-12"], "close": [400.0]}).to_parquet(other / "underlying_prices.parquet")
    units = list(ChainHistoryGitHubMirror(tmp_path).units())
    assert len(units) == 24
    assert history.finish(units[12].read(), "github-mirror", units[12].origin)["underlying_price"].tolist() == [400.0] * 2
    frame = history.finish(units[0].read(), "github-mirror", units[0].origin)
    # 2024-01-15 (Martin Luther King Day) is not a session: dropped.
    assert sorted(set(frame["date"])) == [date(2024, 1, 12), date(2024, 1, 16)]
    assert list(frame["underlying_price"].unique()) == [470.5, 471.5]
    assert set(frame["root"]) == {"SPY"} and frame["quote_time"].isna().all()
    assert history.finish(units[1].read(), "github-mirror", units[1].origin).empty


def test_parse_mirror_rejects_unknown_types():
    options = mirror_options(["2024-01-12"])
    options.loc[0, "type"] = "straddle"
    with pytest.raises(ValueError, match="option types"):
        parse_mirror(options, pd.DataFrame({"date": [], "close": []}))


# ------------------------------------------------------------------ shared


def test_finish_refuses_duplicate_keys():
    row = {"date": date(2024, 1, 12), "ticker": "SPY", "expiry": date(2024, 1, 19), "root": "SPY",
           "option_type": "call", "strike": 470.0}
    with pytest.raises(ValueError, match="share a key"):
        history.finish(pd.DataFrame([row, row]), "x", "origin")


class _FakeLoader(history.ChainHistoryLoader):
    name = "fake-history"
    history_source = "fake"

    def __init__(self, loaded):
        super().__init__()
        self.loaded, self.read_units = loaded, []

    def loaded_origins(self, db):
        return self.loaded

    def units(self):
        for day in (date(2024, 1, 12), date(2024, 1, 16)):
            def read(day=day):
                self.read_units.append(day)
                return pd.DataFrame([{"date": day, "ticker": "SPY", "expiry": date(2024, 1, 19), "root": "SPY",
                                      "option_type": "call", "strike": 470.0}])
            yield history.Unit(f"v1:{day}", day, day, read)


def test_frames_skip_loaded_units_and_honour_the_window():
    loader = _FakeLoader({"v1:2024-01-12"})
    frames = list(loader.frames(None, Window.everything()))
    assert loader.read_units == [date(2024, 1, 16)] and len(frames) == 1
    assert set(frames[0]["source"]) == {"fake"}
    loader = _FakeLoader(set())
    list(loader.frames(None, Window(start=date(2024, 1, 15), end=date(2024, 1, 20))))
    assert loader.read_units == [date(2024, 1, 16)]


def test_loaders_are_manual_with_a_coverage_slice():
    names = {"chain-history-thetadata", "chain-history-optionsdx", "chain-history-github-mirror"}
    assert names <= {s.name for s in all_sources()}
    in_dags = {s.name for _, members in dag_units() for s in members}
    for name in names:
        source = get_source(name)
        assert source.schedule is None and name not in in_dags
        assert schedule_label(source) == "manual"
        (dataset,) = source.datasets()
        assert dataset.column == "date" and dataset.where == (("source", source.history_source),)


# ------------------------------------------------------------------ checks


def _chain(day, expiry, root, forward=100.0, discount=0.99, half_spread=0.05, crossed=False):
    rows = []
    for strike in np.arange(90.0, 111.0, 1.0):
        call = max(forward - strike, 0) * discount + 2.0
        put = call - discount * (forward - strike)
        for kind, mid in (("call", call), ("put", put)):
            bid, ask = mid - half_spread, mid + half_spread
            if crossed and strike == 90.0 and kind == "call":
                bid, ask = ask, bid
            rows.append({"source": "s", "ticker": "^SPX", "date": day, "expiry": expiry, "root": root,
                         "option_type": kind, "strike": strike, "bid": bid, "ask": ask})
    return rows


def test_day_stats_measure_parity_crossed_quotes_and_monthly_roots():
    day = date(2026, 4, 14)
    rows = _chain(day, date(2026, 4, 17), "SPX", crossed=True) + _chain(day, date(2026, 4, 17), "SPXW")
    (stat,) = history_checks.day_stats(pd.DataFrame(rows))
    assert stat["crossed"] == 1
    assert stat["parity_expiries"] == 2 and stat["parity_ratio"] < history_checks.MAX_RATIO
    assert stat["monthly_expiry"] == date(2026, 4, 17) and stat["monthly_roots"] == "SPX,SPXW"


def test_american_parity_leaves_out_the_puts_in_the_money():
    # SPY-like (#74): tight quotes, and the in-the-money puts carry an early
    # exercise premium that grows with the strike above the forward.
    day, expiry = date(2026, 4, 14), date(2026, 4, 24)
    rows = []
    for row in _chain(day, expiry, "SPY", half_spread=0.01):
        row["ticker"] = "SPY"
        if row["option_type"] == "put" and row["strike"] > 100.0:
            premium = 0.03 * (row["strike"] - 100.0)
            row["bid"], row["ask"] = row["bid"] + premium, row["ask"] + premium
        rows.append(row)
    frame = pd.DataFrame(rows)
    european = history_checks._parity(frame, day, european=True)
    (stat,) = history_checks.day_stats(frame)
    assert european["parity_ratio"] > history_checks.MAX_RATIO
    assert stat["parity_expiries"] == 1 and stat["parity_ratio"] < history_checks.MAX_RATIO


def test_summarize_lists_missing_sessions_and_violating_days():
    stats = pd.DataFrame([
        {"source": "s", "ticker": "^SPX", "date": date(2026, 4, 13), "rows": 10, "crossed": 0, "two_sided": 10, "off_grid": 0,
         "parity_expiries": 1, "parity_ratio": 2.0, "parity_pairs": 5, "parity_bound_violations": 1,
         "monthly_expiry": date(2026, 4, 17), "monthly_roots": "SPXW"},
        {"source": "s", "ticker": "^SPX", "date": date(2026, 4, 15), "rows": 10, "crossed": 1, "two_sided": 10, "off_grid": 7,
         "parity_expiries": 1, "parity_ratio": 0.5, "parity_pairs": 5, "parity_bound_violations": 0,
         "monthly_expiry": date(2026, 4, 17), "monthly_roots": "SPX,SPXW"},
    ])
    (summary,) = history_checks.summarize(stats, history.nyse_sessions(date(2026, 4, 1), date(2026, 4, 30)))
    assert summary.missing == [date(2026, 4, 14)]
    assert (summary.parity_days, summary.parity_violating_days) == (2, 1)
    assert (summary.monthly_expiries, summary.monthly_both_roots) == (1, 1)
    assert summary.crossed == 1 and summary.off_grid == {date(2026, 4, 15): 7}


def test_sessions_helper():
    assert history.is_session(date(2024, 1, 16)) and not history.is_session(date(2024, 1, 15))
    assert history.nyse_sessions(date(2024, 1, 12), date(2024, 1, 16)) == [date(2024, 1, 12), date(2024, 1, 16)]


def test_run_all_leaves_the_manual_loaders_out(monkeypatch):
    """`ingest run --all` (the default command of the ingest service) must not
    start a loader of hours: those run only when named."""
    from data_ingest import cli

    ran = []
    monkeypatch.setattr(cli, "run_order", lambda sources: ran.extend(s.name for s in sources) or [])
    cli.main(["run", "--all"])
    assert ran and not any(name.startswith("chain-history-") for name in ran)
