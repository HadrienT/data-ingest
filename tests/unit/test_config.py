"""data_ingest.config reads its paths from the environment (#106)."""

import importlib
from pathlib import Path

import pytest

from data_ingest import config


@pytest.fixture
def reload_config(monkeypatch):
    def _reload(value):
        if value is None:
            monkeypatch.delenv("REFERENCE_DIR", raising=False)
        else:
            monkeypatch.setenv("REFERENCE_DIR", value)
        return importlib.reload(config)

    yield _reload
    monkeypatch.undo()
    importlib.reload(config)


@pytest.mark.parametrize("value", [None, ""])
def test_an_unset_or_empty_reference_dir_is_the_default(reload_config, value):
    # .env.example ships `REFERENCE_DIR=`: empty must not mean the cwd.
    assert reload_config(value).REFERENCE_DIR == Path("data/reference")


def test_a_set_reference_dir_is_used(reload_config):
    assert reload_config("/data/reference").REFERENCE_DIR == Path("/data/reference")


def test_compose_tells_the_containers_where_the_reference_files_are_mounted():
    compose = (Path(__file__).parents[2] / "docker-compose.yml").read_text()
    assert compose.count(":/data/reference:ro") == compose.count("REFERENCE_DIR: /data/reference") == 2


def test_the_terminals_healthcheck_asks_the_address_other_containers_use():
    # On 127.0.0.1 it stayed green while Airflow was refused (#173).
    compose = (Path(__file__).parents[2] / "docker-compose.yml").read_text()
    terminal = compose.split("\n  theta-terminal:\n")[1].split("\n  # ---")[0]
    check = next(line for line in terminal.splitlines() if "test:" in line)
    assert "$$(hostname -i" in check
    assert "127.0.0.1" not in check
