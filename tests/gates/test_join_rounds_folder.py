import os
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest

from gates.fake_gh import FakeGh
from gates.test_join_support import store_round
from gates.test_merge_command import Scenario
from gates.test_merge_repo import lines


@pytest.fixture
def scenario(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> Scenario:
    return Scenario(tmp_path, fake_gh, monkeypatch, "feat(core): change the code")


@pytest.fixture
def unreadable(gates_home: Path) -> Iterator[Path]:
    rounds = gates_home / "rounds"
    yield rounds
    if rounds.exists():
        rounds.chmod(stat.S_IRWXU)


def test_a_folder_of_rounds_that_cannot_be_listed_refuses_the_merge(
    scenario: Scenario, unreadable: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    measured = scenario.repo.commit("feat: code", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()
    store_round("probe-314", branch="feat/x", commit=measured, verdict="fail")
    unreadable.chmod(0)
    assert not os.access(unreadable, os.R_OK), "the folder cannot be read"

    code = scenario.merge()

    err = capsys.readouterr().err
    assert code != 0
    assert "rounds" in err
    assert scenario.merge_calls == []


def test_a_folder_of_rounds_that_does_not_exist_means_no_rounds(
    scenario: Scenario, gates_home: Path
) -> None:
    scenario.repo.commit("feat: code", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()
    assert not (gates_home / "rounds").exists()

    assert scenario.merge() == 0
