from pathlib import Path

import pytest

from devgates.merge_git import merge_base, patch_id_outside_documents
from gates.fake_gh import FakeGh
from gates.test_join_support import store_round
from gates.test_merge_command import Scenario

TWIN = ".claude/hooks/twin.py"
BLOCK = ["c1\n", "c2\n", "c3\n", "TARGET\n", "c4\n", "c5\n", "c6\n"]
FILLER = [f"filler {number}\n" for number in range(12)]


def twin_text(first: str = "TARGET\n", second: str = "TARGET\n") -> str:
    one = [first if line == "TARGET\n" else line for line in BLOCK]
    two = [second if line == "TARGET\n" else line for line in BLOCK]
    return "".join(one + FILLER + two)


@pytest.fixture
def scenario(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> Scenario:
    scenario = Scenario(tmp_path, fake_gh, monkeypatch, "feat(core): change the hook")
    scenario.repo.checkout("main")
    scenario.repo.commit("feat: hook", {TWIN: twin_text()})
    scenario.repo.checkout("feat/x")
    scenario.repo.git("rebase", "--quiet", "main")
    return scenario


def edit_first(scenario: Scenario) -> str:
    return scenario.repo.commit("feat: edit", {TWIN: twin_text(first="CHANGED\n")})


def move_edit_to_second(scenario: Scenario) -> str:
    return scenario.repo.commit("feat: move", {TWIN: twin_text(second="CHANGED\n")})


def same_patch_id(scenario: Scenario, measured: str, head: str) -> bool:
    base = merge_base(scenario.repo.path, "main", head)
    return patch_id_outside_documents(
        scenario.repo.path, base, measured
    ) == patch_id_outside_documents(scenario.repo.path, base, head)


def test_an_edit_moved_to_another_place_of_the_file_is_not_the_code_that_was_reviewed(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    measured = edit_first(scenario)
    assert scenario.review() == 0
    head = move_edit_to_second(scenario)
    assert same_patch_id(scenario, measured, head), "the two edits have the same patch id"
    scenario.pass_checks()

    code = scenario.merge()

    assert code != 0
    assert "refused [review_again]" in capsys.readouterr().err
    assert scenario.merge_calls == []


def test_an_edit_moved_to_another_place_of_the_file_is_not_the_code_a_round_measured(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    measured = edit_first(scenario)
    head = move_edit_to_second(scenario)
    assert same_patch_id(scenario, measured, head), "the two edits have the same patch id"
    scenario.pass_checks()
    assert scenario.review() == 0
    store_round("probe-314", branch="feat/x", commit=measured, verdict="pass")

    code = scenario.merge()

    err = capsys.readouterr().err
    assert code != 0
    assert "refused [round_verdict]" in err
    assert "changed after" in err
    assert scenario.merge_calls == []


def test_the_same_edit_in_a_later_commit_of_the_same_file_keeps_the_review(
    scenario: Scenario,
) -> None:
    edit_first(scenario)
    assert scenario.review() == 0
    scenario.repo.commit("docs: note", {"docs/note.md": "a note\n"})
    scenario.pass_checks()

    assert scenario.merge() == 0
    assert len(scenario.merge_calls) == 1
