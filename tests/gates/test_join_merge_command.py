from pathlib import Path

import pytest

from gates.fake_gh import FakeGh
from gates.test_join_support import Result, store_round
from gates.test_merge_command import Scenario
from gates.test_merge_repo import lines


@pytest.fixture
def scenario(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> Scenario:
    return Scenario(tmp_path, fake_gh, monkeypatch, "feat(core): change the code")


def commit_code(scenario: Scenario, name: str = "a") -> str:
    return scenario.repo.commit("feat: code", {f"src/muninn/core/{name}.py": lines(3)})


def a_round(
    name: str,
    commit: str,
    verdict: Result | None,
    frozen_at: str = "2026-11-27T06:00:00Z",
) -> None:
    store_round(name, branch="feat/x", commit=commit, verdict=verdict, frozen_at=frozen_at)


def test_a_round_that_passed_on_the_head_lets_the_merge_through(scenario: Scenario) -> None:
    measured = commit_code(scenario)
    scenario.pass_checks()
    a_round("probe-314", measured, "pass")

    assert scenario.merge() == 0
    assert len(scenario.merge_calls) == 1


@pytest.mark.parametrize("verdict", ["none", "fail", None])
def test_a_round_that_did_not_pass_refuses_the_merge_and_gh_never_merges(
    scenario: Scenario,
    capsys: pytest.CaptureFixture[str],
    verdict: Result | None,
) -> None:
    measured = commit_code(scenario)
    scenario.pass_checks()
    a_round("probe-314", measured, verdict)

    code = scenario.merge()

    err = capsys.readouterr().err
    assert code != 0
    assert "refused [round_verdict]" in err
    assert "probe-314" in err
    assert scenario.merge_calls == []


def test_a_change_under_docs_after_the_measured_commit_lets_the_merge_through(
    scenario: Scenario,
) -> None:
    measured = commit_code(scenario)
    scenario.repo.commit("docs: note", {"docs/note.md": lines(40)})
    scenario.pass_checks()
    a_round("probe-314", measured, "pass")

    assert scenario.merge() == 0
    assert len(scenario.merge_calls) == 1


def test_a_change_under_src_after_the_measured_commit_refuses_and_says_the_code_changed(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    measured = commit_code(scenario)
    commit_code(scenario, "b")
    scenario.pass_checks()
    a_round("probe-314", measured, "pass")

    code = scenario.merge()

    err = capsys.readouterr().err
    assert code != 0
    assert "refused [round_verdict]" in err
    assert "changed after" in err
    assert scenario.merge_calls == []


def test_a_round_measured_before_a_rebase_onto_a_newer_main_still_counts(
    scenario: Scenario,
) -> None:
    measured = commit_code(scenario)
    scenario.repo.checkout("main")
    scenario.repo.commit("chore: newer main", {"src/other.py": lines(5)})
    scenario.repo.checkout("feat/x")
    scenario.repo.git("rebase", "--quiet", "main")
    scenario.pass_checks()
    a_round("probe-314", measured, "pass")

    assert scenario.merge() == 0


def test_the_newest_round_of_the_branch_decides(scenario: Scenario) -> None:
    measured = commit_code(scenario)
    scenario.pass_checks()
    a_round("older", measured, "pass", frozen_at="2026-11-27T06:00:00Z")
    a_round("newer", measured, "none", frozen_at="2026-11-27T07:00:00Z")

    assert scenario.merge() != 0
    assert scenario.merge_calls == []

    a_round("older", measured, "none", frozen_at="2026-11-27T06:00:00Z")
    a_round("newer", measured, "pass", frozen_at="2026-11-27T07:00:00Z")

    assert scenario.merge() == 0


def test_a_round_that_names_another_branch_does_not_gate_this_one(scenario: Scenario) -> None:
    commit_code(scenario)
    scenario.pass_checks()
    store_round("other", branch="feat/y", commit=None, verdict="none")

    assert scenario.merge() == 0


def test_a_round_with_no_merge_gate_does_not_gate_any_branch(scenario: Scenario) -> None:
    commit_code(scenario)
    scenario.pass_checks()
    store_round("probe", branch=None, commit=None, verdict="none")

    assert scenario.merge() == 0


def test_a_measured_commit_that_is_not_in_the_repository_refuses(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_code(scenario)
    scenario.pass_checks()
    a_round("probe-314", "e" * 40, "pass")

    assert scenario.merge() != 0
    assert "measured commit" in capsys.readouterr().err
    assert scenario.merge_calls == []


def test_a_round_that_cannot_be_read_is_an_error_and_not_a_pass(
    scenario: Scenario, gates_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_code(scenario)
    scenario.pass_checks()
    broken = gates_home / "rounds" / "broken"
    broken.mkdir(parents=True)
    (broken / "manifest.json").write_text("{not json")

    assert scenario.merge() != 0
    assert "broken" in capsys.readouterr().err
    assert scenario.merge_calls == []


def put_flow_on_main(scenario: Scenario) -> None:
    scenario.repo.checkout("main")
    scenario.repo.commit("feat: flow", {"src/muninn/flows/audit/flow.yaml": "name: audit\n"})
    scenario.repo.checkout("feat/x")
    scenario.repo.git("rebase", "--quiet", "main")


def test_a_change_to_a_flow_on_main_with_no_round_is_refused_even_with_a_review(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    put_flow_on_main(scenario)
    scenario.repo.commit("feat: prompt", {"src/muninn/flows/audit/task.md": "look\n"})
    scenario.pass_checks()
    assert scenario.review() == 0

    code = scenario.merge()

    err = capsys.readouterr().err
    assert code != 0
    assert "refused [flow_needs_round]" in err
    assert "audit" in err
    assert "merge_gate" in err
    assert scenario.merge_calls == []


def test_a_change_to_a_flow_on_main_with_a_passing_round_is_let_through(
    scenario: Scenario,
) -> None:
    put_flow_on_main(scenario)
    measured = scenario.repo.commit("feat: prompt", {"src/muninn/flows/audit/task.md": "look\n"})
    scenario.pass_checks()
    assert scenario.review() == 0
    a_round("probe-314", measured, "pass")

    assert scenario.merge() == 0
    assert len(scenario.merge_calls) == 1


def test_a_flow_folder_added_by_the_pull_request_needs_no_round(scenario: Scenario) -> None:
    scenario.repo.commit("feat: flow", {"src/muninn/flows/brand-new/flow.yaml": lines(146)})
    scenario.pass_checks()
    assert scenario.review() == 0

    assert scenario.merge() == 0


def test_a_change_to_a_flow_that_main_gained_after_the_branch_was_cut_is_refused(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.repo.commit("feat: prompt", {"src/muninn/flows/audit/task.md": "look\n"})
    scenario.repo.checkout("main")
    scenario.repo.commit("feat: flow", {"src/muninn/flows/audit/flow.yaml": "name: audit\n"})
    scenario.repo.checkout("feat/x")
    scenario.pass_checks()
    assert scenario.review() == 0

    code = scenario.merge()

    err = capsys.readouterr().err
    assert code != 0
    assert "refused [flow_needs_round]" in err
    assert scenario.merge_calls == []


def break_verdict(gates_home: Path, name: str) -> None:
    (gates_home / "rounds" / name / "verdict.json").write_text("{not json")


def test_an_unreadable_verdict_of_a_round_of_another_branch_does_not_stop_the_merge(
    scenario: Scenario, gates_home: Path
) -> None:
    measured = commit_code(scenario)
    scenario.pass_checks()
    a_round("mine", measured, "pass")
    store_round("other", branch="feat/y", commit=None, verdict="none")
    break_verdict(gates_home, "other")

    assert scenario.merge() == 0
    assert len(scenario.merge_calls) == 1


def test_an_unreadable_verdict_of_the_round_that_gates_the_branch_refuses_the_merge(
    scenario: Scenario, gates_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    measured = commit_code(scenario)
    scenario.pass_checks()
    a_round("mine", measured, "pass")
    break_verdict(gates_home, "mine")

    assert scenario.merge() != 0
    err = capsys.readouterr().err
    assert "verdict of the round" in err
    assert "mine" in err
    assert scenario.merge_calls == []


def test_two_rounds_frozen_in_the_same_second_are_told_apart_by_the_comment_id(
    scenario: Scenario,
) -> None:
    measured = commit_code(scenario)
    scenario.pass_checks()

    def tied(name: str, commit: str, verdict: Result, comment_id: int) -> None:
        store_round(
            name,
            branch="feat/x",
            commit=commit,
            verdict=verdict,
            frozen_at="2026-11-27T06:00:00Z",
            comment_id=comment_id,
        )

    tied("aaa-first-name", measured, "none", 5)
    tied("zzz-last-name", measured, "pass", 9)

    assert scenario.merge() == 0

    tied("aaa-first-name", measured, "pass", 9)
    tied("zzz-last-name", measured, "none", 5)

    assert scenario.merge() == 0
