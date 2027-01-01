"""The DAG file's wiring, with a stub standing in for Airflow: a source with
inputs is scheduled on their Assets, and every run publishes its own."""

import importlib.util
import sys
import types
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def dags():
    built = {}

    class Dag:
        def __init__(self, **kwargs):
            self.kwargs, self.dag_id = kwargs, kwargs["dag_id"]
            built[self.dag_id] = self

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class Asset:
        def __init__(self, name):
            self.name = name

        def __eq__(self, other):
            return isinstance(other, Asset) and other.name == self.name

        def __repr__(self):
            return f"Asset({self.name!r})"

    def task(**kwargs):
        def decorate(fn):
            def call():
                built[list(built)[-1]].task = kwargs
            return call
        return decorate

    sdk = types.ModuleType("airflow.sdk")
    sdk.DAG, sdk.Asset, sdk.task = Dag, Asset, task
    sdk.Param = lambda *a, **k: None
    saved = {name: sys.modules.get(name) for name in ("airflow", "airflow.sdk", "pendulum")}
    sys.modules.setdefault("airflow", types.ModuleType("airflow"))
    sys.modules["airflow.sdk"] = sdk
    sys.modules.setdefault("pendulum", types.SimpleNamespace(datetime=lambda *a, **k: None))
    modules = []
    for name in ("data_ingest_dags", "option_files_dag"):
        path = Path(__file__).parents[2] / "airflow" / "dags" / f"{name}.py"
        spec = importlib.util.spec_from_file_location(name, path)
        modules.append(importlib.util.module_from_spec(spec))
        spec.loader.exec_module(modules[-1])
    module = modules[0]
    yield module, built, Asset
    for name, value in saved.items():
        if value is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = value


def test_a_source_with_inputs_runs_on_their_assets(dags):
    _, built, Asset = dags
    schedule = built["ingest_options_chain_iv"].kwargs["schedule"]
    assert schedule == [
        Asset("data-ingest/options-chain-snapshot"), Asset("data-ingest/sp500-prices"),
        Asset("data-ingest/dividend-yields"), Asset("data-ingest/equity-dividends"),
        Asset("data-ingest/equity-splits"),
    ]


def test_a_source_without_inputs_keeps_its_cron_and_publishes_its_asset(dags):
    _, built, Asset = dags
    snapshot = built["ingest_options_chain_snapshot"]
    assert snapshot.kwargs["schedule"] == "20 16 * * 1-5"
    assert snapshot.task["outlets"] == [Asset("data-ingest/options-chain-snapshot")]


def test_a_batch_has_one_dag_that_publishes_every_members_asset(dags):
    _, built, Asset = dags
    members = ["sp500-prices", "equity-raw-prices", "equity-dividends", "equity-splits"]
    for name in members:
        assert f"ingest_{name.replace('-', '_')}" not in built
    batch = built["ingest_us_daily"]
    assert batch.kwargs["schedule"] == "0 22 * * 1-5"
    assert sorted(a.name for a in batch.task["outlets"]) == sorted(f"data-ingest/{n}" for n in members)


def test_a_batch_runs_every_source_then_fails_if_one_did(dags, monkeypatch):
    module, _, _ = dags
    ran = []

    def run_source(db, source, window):
        ran.append(source.name)
        if source.name == "equity-raw-prices":
            raise RuntimeError("Yahoo down")
        return 1

    monkeypatch.setattr(module, "Database", lambda dsn: None)
    monkeypatch.setattr(module, "run_source", run_source)
    monkeypatch.setattr(module, "Window", type("W", (), {"everything": staticmethod(lambda: None)}))
    names = ["sp500-prices", "equity-raw-prices", "equity-dividends"]
    with pytest.raises(RuntimeError, match="equity-raw-prices"):
        module.run_unit(names, full=True)
    assert ran == names


def test_no_static_execution_timeout_cuts_a_full_run_short(dags):
    module, built, _ = dags
    assert "execution_timeout" not in module.DEFAULT_ARGS
    assert module.FULL_RUN_TIMEOUT > module.RUN_TIMEOUT


def test_time_limit_raises_once_the_limit_has_passed(dags):
    import time
    from datetime import timedelta

    module, _, _ = dags
    with pytest.raises(module.RunTimeout):
        with module.time_limit(timedelta(seconds=0.05)):
            time.sleep(1)
    with module.time_limit(timedelta(seconds=5)):
        pass


def test_the_check_of_the_files_runs_after_a_load_that_publishes_its_asset(dags):
    _, built, Asset = dags
    after = built["option_files_check"].kwargs["schedule"]
    assert after == built["ingest_options_chain_thetadata"].task["outlets"] == [Asset("data-ingest/options-chain-thetadata")]


def test_every_dag_tells_when_it_fails(dags):
    _, built, _ = dags
    assert built
    assert all(callable(dag.kwargs["default_args"]["on_failure_callback"]) for dag in built.values())
