from pathlib import Path

import pytest

from devgates import pstack
from devgates.gh import PROGRAM_VARIABLE
from devgates.paths import HOME_VARIABLE
from gates.fake_gh import FakeGh


@pytest.fixture(autouse=True)
def gates_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "gates-home"
    monkeypatch.setenv(HOME_VARIABLE, str(home))
    return home


@pytest.fixture(autouse=True)
def no_claude_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


@pytest.fixture(autouse=True)
def fake_gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeGh:
    fake = FakeGh(tmp_path / "fake-gh")
    fake.install()
    monkeypatch.setenv(PROGRAM_VARIABLE, str(fake.program))
    return fake


@pytest.fixture
def pstack_records(gates_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder `gates_home` as the home of the pstack records, for tests that run in-process.
    A command run as a subprocess keeps its records in the repository it is run in."""
    monkeypatch.setattr(pstack, "records_folder", lambda: gates_home / "pstack")
    return gates_home
