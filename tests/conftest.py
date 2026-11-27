import os
import sqlite3
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from fake_docker import FakeDocker, install_fake_docker
from muninn.adapters import prices
from sample_prices import sample_prices_text

API_KEY_VARIABLES = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-live",
        action="store_true",
        default=False,
        help="run tests that call real LLM providers",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--run-live"):
        return
    skip_live = pytest.mark.skip(reason="needs --run-live")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)


@pytest.fixture(autouse=True)
def _without_api_keys(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    if request.config.getoption("--run-live"):
        return
    for name in API_KEY_VARIABLES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def muninn_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "muninn-home"
    monkeypatch.setenv("MUNINN_HOME", str(home))
    return home


@pytest.fixture(autouse=True)
def _offline_prices(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prices, "fetch_litellm_prices", sample_prices_text)


REAL_DOCKER_GUARD = """#!/bin/sh
echo "a test reached the real docker command" >&2
exit 97
"""


@pytest.fixture(autouse=True)
def _never_reach_real_docker(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> None:
    if request.node.get_closest_marker("docker"):
        return
    directory = tmp_path_factory.mktemp("docker-guard")
    guard = directory / "docker"
    guard.write_text(REAL_DOCKER_GUARD)
    guard.chmod(guard.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{directory}:{os.environ.get('PATH', '')}")


@pytest.fixture
def fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
    return install_fake_docker(tmp_path, monkeypatch)


@pytest.fixture
def after_next_read(monkeypatch: pytest.MonkeyPatch) -> Callable[[Callable[[], None]], None]:
    """Arms a hook that runs once, right after the book closes the next connection it opened.

    Another command acts exactly when the guard has finished one read, with no waiting."""
    real_connect = sqlite3.connect
    pending: list[Callable[[], None]] = []

    class Connection(sqlite3.Connection):
        def close(self) -> None:
            super().close()
            if pending:
                pending.pop()()

    def connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection: sqlite3.Connection = real_connect(*args, **{**kwargs, "factory": Connection})
        return connection

    monkeypatch.setattr(sqlite3, "connect", connect)
    return pending.append
