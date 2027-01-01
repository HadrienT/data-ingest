"""One message when a source starts to fail, and nothing secret in it (#174)."""

import types

import pytest
import requests

from data_ingest import config
from data_ingest.core import alerts

TOPIC = "https://ntfy.example/topic-nobody-should-log"


@pytest.fixture
def sent(monkeypatch):
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs))
        return types.SimpleNamespace(raise_for_status=lambda: None)

    monkeypatch.setattr(config, "NTFY_URL", TOPIC)
    monkeypatch.setattr(alerts.requests, "post", post)
    return calls


def context(previous_state=None, error=None):
    def previous():
        if error:
            raise error
        return previous_state and types.SimpleNamespace(state=previous_state)

    return {
        "ti": types.SimpleNamespace(get_previous_dagrun=previous),
        "dag_run": types.SimpleNamespace(dag_id="ingest_x", run_id="scheduled__2026-12-31"),
        "exception": RuntimeError("password=hunter2"),
    }


@pytest.mark.parametrize("case", [{}, {"previous_state": "success"}, {"error": RuntimeError("no API")}])
def test_a_source_that_starts_to_fail_is_told_without_its_error(sent, case):
    alerts.run_failed(context(**case))
    [(url, kwargs)] = sent
    assert url == TOPIC
    assert kwargs["headers"]["Title"] == "data-ingest: ingest_x failed"
    assert "scheduled__2026-12-31" in kwargs["data"]
    assert "hunter2" not in str(kwargs)


def test_a_source_that_was_already_failing_is_not_told_again(sent):
    alerts.run_failed(context("failed"))
    assert sent == []


def test_without_a_topic_nothing_is_sent(sent, monkeypatch):
    monkeypatch.setattr(config, "NTFY_URL", "")
    alerts.run_failed(context())
    assert sent == []


def test_a_message_that_cannot_be_sent_raises_nothing_and_keeps_the_topic_secret(sent, monkeypatch, caplog):
    def refused(url, **kwargs):
        raise requests.ConnectionError(f"cannot reach {url}")

    monkeypatch.setattr(alerts.requests, "post", refused)
    alerts.run_failed(context())
    assert "ConnectionError" in caplog.text
    assert TOPIC not in caplog.text
