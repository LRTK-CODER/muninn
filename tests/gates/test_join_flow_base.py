from pathlib import Path

import pytest

from gates.fake_gh import FakeGh
from gates.test_merge_command import Scenario


@pytest.fixture
def scenario(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> Scenario:
    return Scenario(tmp_path, fake_gh, monkeypatch, "feat(audit): change the prompt")


def parent_branch_with_the_flow(scenario: Scenario) -> str:
    scenario.repo.checkout("main")
    scenario.repo.branch("feat/parent")
    parent = scenario.repo.commit(
        "feat: flow", {"src/muninn/flows/audit/flow.yaml": "name: audit\n"}
    )
    scenario.repo.checkout("feat/x")
    scenario.repo.git("rebase", "--quiet", "feat/parent")
    return parent


def test_a_follow_up_that_edits_a_flow_its_parent_adds_is_not_asked_for_a_round(
    scenario: Scenario,
) -> None:
    parent = parent_branch_with_the_flow(scenario)
    scenario.repo.commit("feat: prompt", {"src/muninn/flows/audit/task.md": "look\n"})
    scenario.pass_checks()
    assert scenario.review() == 0

    assert scenario.merge(base_oid=parent) == 0
    assert len(scenario.merge_calls) == 1


def test_a_follow_up_that_edits_a_flow_that_main_has_is_asked_for_a_round(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.repo.checkout("main")
    scenario.repo.commit("feat: flow", {"src/muninn/flows/audit/flow.yaml": "name: audit\n"})
    scenario.repo.checkout("feat/x")
    scenario.repo.git("rebase", "--quiet", "main")
    scenario.repo.checkout("main")
    scenario.repo.branch("feat/parent")
    parent = scenario.repo.commit("feat: more", {"src/muninn/core/a.py": "a\n"})
    scenario.repo.checkout("feat/x")
    scenario.repo.git("rebase", "--quiet", "feat/parent")
    scenario.repo.commit("feat: prompt", {"src/muninn/flows/audit/task.md": "look\n"})
    scenario.pass_checks()
    assert scenario.review() == 0

    code = scenario.merge(base_oid=parent)

    assert code != 0
    assert "refused [flow_needs_round]" in capsys.readouterr().err
    assert scenario.merge_calls == []
