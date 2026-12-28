"""options-chain-thetadata against a fake Theta Terminal: the sessions it
asks for, what it writes, and that a missing session fails the run."""

from datetime import date

import pytest
import requests

from data_ingest.core.source import Window
from data_ingest.registry import dag_units, get_source
from data_ingest.sources import options_chain_thetadata as theta
from data_ingest.sources.options_chain_thetadata import MissingSessions, OptionsChainThetaData, nyse_sessions
from synthetic_history import THETA_HEADER, theta_line

TICKERS = ["^SPX", "^XSP", "SPY", "QQQ", "IWM"]


class _Response:
    def __init__(self, status, text):
        self.status_code, self.text = status, text


class _Terminal:
    """Answers like the v3 API: a CSV per (root, day), 472 when it has none;
    `script` overrides the answers of one (root, day) in turn."""

    def __init__(self, missing=(), script=None):
        self.missing, self.script, self.calls = set(missing), dict(script or {}), []

    def get(self, url, params, timeout):
        root, day = params["symbol"], params["start_date"]
        self.calls.append((root, day))
        assert url.endswith("/v3/option/history/eod") and params["expiration"] == "*"
        queued = self.script.get((root, day))
        if queued:
            answer = queued.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return _Response(*answer)
        if (root, day) in self.missing:
            return _Response(472, "No data found for your request")
        iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
        lines = [THETA_HEADER, theta_line(root, "2026-12-18", 100, "PUT", day=iso),
                 theta_line(root, "2026-12-18", 100, "CALL", day=iso)]
        return _Response(200, "\n".join(lines) + "\n")


class _Source(OptionsChainThetaData):
    def __init__(self, terminal, stored=None):
        super().__init__(session=terminal, pace=0.0)
        self.stored = stored

    def registered(self, db):
        days = nyse_sessions(date(2026, 11, 2), self.stored) if self.stored else []
        return {(day, ticker) for day in days for ticker in TICKERS}


def _run(source, window=Window(start=date(2026, 12, 7), end=date(2026, 12, 15))):
    return [(frame, source._origin) for frame in source.frames(None, window)]


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    real = OptionsChainThetaData.due
    monkeypatch.setattr(OptionsChainThetaData, "due",
                        lambda self, db, window, today=None: real(self, db, window, today or date(2026, 12, 15)))


def test_asks_for_the_sessions_after_the_last_stored():
    source = _Source(_Terminal(), stored=date(2026, 12, 11))
    # Stored to Friday; today Tuesday: Monday only.
    assert source.due(None, Window()) == {date(2026, 12, 14): TICKERS}
    assert _Source(_Terminal(), stored=date(2026, 12, 14)).due(None, Window()) == {}
    # Stored long ago: everything since.
    assert list(_Source(_Terminal(), stored=date(2026, 12, 1)).due(None, Window())) == nyse_sessions(
        date(2026, 12, 2), date(2026, 12, 14))
    # Nothing stored: the window's sessions.
    assert list(_Source(_Terminal()).due(None, Window(start=date(2026, 12, 10)))) == [
        date(2026, 12, 10), date(2026, 12, 11), date(2026, 12, 14)]
    assert list(_Source(_Terminal()).due(None, Window.everything()))[0] == date(2023, 6, 1)


def test_a_run_that_stopped_between_two_tickers_leaves_the_others_due(monkeypatch):
    source = _Source(_Terminal(), stored=date(2026, 12, 14))
    whole = source.registered(None)
    monkeypatch.setattr(source, "registered", lambda db: whole - {(date(2026, 12, 14), "SPY"), (date(2026, 12, 11), "IWM")})
    assert source.due(None, Window()) == {date(2026, 12, 11): ["IWM"], date(2026, 12, 14): ["SPY"]}
    assert [f["ticker"].iloc[0] for f, _ in _run(source)] == ["IWM", "SPY"]


def test_writes_one_frame_per_ticker_and_session():
    terminal = _Terminal()
    frames = _run(_Source(terminal, stored=date(2026, 12, 11)))
    assert [f["ticker"].iloc[0] for f, _ in frames] == ["^SPX", "^XSP", "SPY", "QQQ", "IWM"]
    spx, origin = frames[0]
    assert sorted(spx["root"].unique()) == ["SPX", "SPXW"] and set(spx["date"]) == {date(2026, 12, 14)}
    assert set(spx["source"]) == {"thetadata"} and len(spx) == 4
    assert origin == "v1:api:SPXW/2026-12-14+SPX/2026-12-14"
    assert len(terminal.calls) == 6


def test_a_missing_session_fails_the_run_after_the_others_are_written():
    terminal = _Terminal(missing={("SPX", "20261214")})
    source = _Source(terminal, stored=date(2026, 12, 11))
    written = []
    with pytest.raises(MissingSessions, match=r"2026-12-14 \^SPX \(SPX\)"):
        for frame in source.frames(None, Window()):
            written.append(frame["ticker"].iloc[0])
    assert written == ["^XSP", "SPY", "QQQ", "IWM"]


def test_transient_errors_are_retried(monkeypatch):
    monkeypatch.setattr(theta.time, "sleep", lambda s: None)
    terminal = _Terminal(script={("SPY", "20261214"): [
        (478, "Invalid session ID"), requests.ConnectionError("refused")]})
    frames = _run(_Source(terminal, stored=date(2026, 12, 11)))
    assert len(frames) == 5
    assert terminal.calls.count(("SPY", "20261214")) == 3


def test_a_refusal_or_too_many_failures_raise(monkeypatch):
    monkeypatch.setattr(theta.time, "sleep", lambda s: None)
    terminal = _Terminal(script={("SPXW", "20261214"): [(403, "subscription")]})
    with pytest.raises(RuntimeError, match="refused, HTTP 403"):
        _run(_Source(terminal, stored=date(2026, 12, 11)))
    terminal = _Terminal(script={("SPXW", "20261214"): [(503, "busy")] * theta.ATTEMPTS})
    with pytest.raises(RuntimeError, match="failed 5 times"):
        _run(_Source(terminal, stored=date(2026, 12, 11)))


def test_base_url_from_the_environment(monkeypatch):
    monkeypatch.setenv("THETADATA_URL", "http://theta-terminal:25503/")
    assert theta.base_url() == "http://theta-terminal:25503"
    monkeypatch.delenv("THETADATA_URL")
    assert theta.base_url() == "http://127.0.0.1:25503"


def test_scheduled_in_new_york_with_its_coverage():
    source = get_source("options-chain-thetadata")
    assert source.schedule and source.schedule_timezone == "America/New_York"
    assert "options-chain-thetadata" in {s.name for _, members in dag_units() for s in members}
    (dataset,) = source.datasets()
    assert dataset.where == (("source", "thetadata"),)
