"""The nightly calibration: which days it takes, and what it writes of one."""

import json
import subprocess
from datetime import date
from pathlib import Path

import pytest

from data_ingest.core.source import Window
from data_ingest.sources import microstructure_calibration as mc


def result(day="2026-12-14"):
    """A result file of `qm-calibrate-day`, cut to two parameters and two hours."""
    return {
        "version": 1,
        "library": {"version": "0.1.0", "git_sha": "abc"},
        "venue": "bitstamp", "pair": "btcusd", "day": day,
        "quality": {"events": 10, "gaps": 1}, "recorder": {"disconnections": 2},
        "parameters": {"k": [0.004, 0.003, 0.005], "ofi_beta": [None, None, None]},
        "fit": {"orders": 7, "exp_ks": 0.05},
        "hour_names": ["k", "sigma_60s"],
        "hours": [
            {"quoted_seconds": 3600.0, "orders": 5, "values": [[0.01, 0.009, 0.02], [500, 400, 600]]},
            {"quoted_seconds": 0.0, "orders": 0, "values": [[None, None, None], [None, None, None]]},
        ],
    }


def recorded(root, *days):
    folder = root / "bitstamp" / "btcusd"
    folder.mkdir(parents=True)
    for day in days:
        (folder / f"btcusd-{day}.json").write_text(json.dumps({"day": day}))
        (folder / f"btcusd-{day}.qmev.xz").write_bytes(b"")
    return folder


@pytest.fixture
def seen(monkeypatch):
    """Stands for the library, which only the Airflow image has: the days asked."""
    names = []

    def calibrate(path):
        names.append(path.name)
        if "12-15" in path.name:
            raise ValueError("truncated record")
        return result(path.name[7:17])

    monkeypatch.setattr(mc, "calibrate", calibrate)
    return names


def test_a_result_becomes_one_row_per_parameter_and_period():
    rows = mc.rows_of(result())
    found = {(r[3], r[4]): r[5:] for r in rows}
    assert len(found) == len(rows) == 2 + 2 + 3 + 2 * 4
    assert found[-1, "k"] == (0.004, 0.003, 0.005, "abc")
    assert found[-1, "ofi_beta"] == (None, None, None, "abc")
    assert found[-1, "exp_ks"] == (0.05, None, None, "abc")
    assert found[-1, "quality.gaps"][0] == 1 and found[-1, "recorder.disconnections"][0] == 2
    assert found[0, "sigma_60s"][:3] == (500, 400, 600)
    assert found[1, "quoted_seconds"][0] == 0 and found[1, "k"][0] is None
    assert {r[:3] for r in rows} == {("bitstamp", "btcusd", date(2026, 12, 14))}


def test_a_result_of_another_version_is_refused():
    with pytest.raises(ValueError, match="version 2"):
        mc.rows_of(result() | {"version": 2})


def test_only_closed_days_with_events_in_the_window(tmp_path, monkeypatch, seen):
    folder = recorded(tmp_path, "2026-12-12", "2026-12-13", "2026-12-14", "2026-12-16")
    (folder / "btcusd-2026-12-13.qmev.xz").unlink()
    (folder / "broken.json").write_text("{")
    monkeypatch.setattr(mc, "CAPTURE_DIR", tmp_path)
    source = mc.MicrostructureCalibration()
    frames = list(source.days(Window.everything(), today=date(2026, 12, 16)))
    assert seen == ["btcusd-2026-12-12.qmev.xz", "btcusd-2026-12-14.qmev.xz"]
    assert len(frames) == 2 and list(frames[0].columns) == source.table.column_names
    window = Window(start=date(2026, 12, 13), end=date(2026, 12, 16))
    assert len(list(source.days(window, today=date(2026, 12, 16)))) == 1


def test_a_day_that_fails_does_not_stop_the_others_and_fails_the_run(tmp_path, monkeypatch, seen):
    recorded(tmp_path, "2026-12-14", "2026-12-15", "2026-12-16")
    monkeypatch.setattr(mc, "CAPTURE_DIR", tmp_path)
    written = []
    with pytest.raises(RuntimeError, match="btcusd-2026-12-15"):
        for frame in mc.MicrostructureCalibration().days(Window.everything(), today=date(2026, 12, 17)):
            written.append(frame["date"].iloc[0])
    assert written == [date(2026, 12, 14), date(2026, 12, 16)]


def test_the_library_runs_apart_on_one_thread(tmp_path, monkeypatch):
    calls = []

    def run(command, env, **_):
        calls.append((command, env))
        out = Path(command[command.index("--out") + 1]) / "bitstamp" / "btcusd"
        out.mkdir(parents=True)
        (out / "btcusd-2026-12-14.json").write_text(json.dumps(result()))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "56")
    monkeypatch.setattr(subprocess, "run", run)
    assert mc.calibrate(tmp_path / "btcusd-2026-12-14.qmev.xz") == result()
    (command, env), = calls
    assert command[:3] == ["nice", "-n", "15"] and command[-2:] == ["--jobs", "1"]
    assert {env[f"{lib}_NUM_THREADS"] for lib in ("OMP", "OPENBLAS", "MKL")} == {"1"}
    monkeypatch.setattr(subprocess, "run", lambda c, **_: subprocess.CompletedProcess(c, 1, "FAILED: gap", ""))
    with pytest.raises(ValueError, match="FAILED: gap"):
        mc.calibrate(tmp_path / "btcusd-2026-12-14.qmev.xz")
