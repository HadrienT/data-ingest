"""scripts/profile_chain_iv.py against a real Postgres: it measures, compares, and
leaves the stored tables as they were."""

import importlib
from datetime import timedelta
from pathlib import Path

import pytest
from synthetic_options import DAY
from test_options_chain_history_iv_db import SCHEMA, _HistoryIV, _loads, _store_history, clean, db  # noqa: F401

from data_ingest.core.runner import run_source
from data_ingest.core.source import Window

pytestmark = pytest.mark.postgres


@pytest.fixture
def profile(monkeypatch):
    # On the path, which its worker processes inherit, rather than loaded from its file.
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    return importlib.import_module("profile_chain_iv")


def test_it_measures_and_writes_nothing(db, clean, profile, monkeypatch, tmp_path, capsys):  # noqa: F811
    for day in (DAY, DAY - timedelta(days=1)):
        _store_history(db, "optionsdx", day)
    run_source(db, _HistoryIV(), Window(start=DAY, end=DAY))
    before = _loads(db)
    kept = str(tmp_path / "rows.pkl")
    profile.main(["days", "--save", kept], schema=SCHEMA)
    profile.main(["days", "--against", kept], schema=SCHEMA)
    out = capsys.readouterr().out
    assert "NOT THE SAME" not in out and "| implied_vol |" in out
    gaps = [line.split("|")[4].strip() for line in out.split("largest gap |")[1].splitlines()[2:] if line]
    assert gaps and set(gaps) == {"0.0e+00"}
    monkeypatch.setattr(profile, "MEMORY_LEFT_GB", 0.0)
    profile.main(["scaling", "--workers", "2", "--count", "2"], schema=SCHEMA)
    assert "| 2 |" in capsys.readouterr().out
    assert _loads(db) == before
