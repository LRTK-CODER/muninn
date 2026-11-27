from pathlib import Path

import pytest

from devgates import post
from gates.fake_gh import FakeGh
from gates.fake_muninn import APP_RUNS, World, build_world
from gates.test_join_support import store_round
from gates.test_merge_command import MODEL_REFUSED, Scenario
from gates.test_merge_repo import lines

LATER = "2026-11-27T09:30:00Z"


@pytest.fixture
def world(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(tmp_path, fake_gh, monkeypatch)


@pytest.fixture
def scenario(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> Scenario:
    return Scenario(tmp_path, fake_gh, monkeypatch, "feat(audit): change the flow")


def test_slip_1_a_rule_edited_after_the_first_run_gives_no_verdict(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()
    assert world.start() == 0
    world.comment_says(world.rule_path.read_text().replace("0.05", "-1.0"), updated_at=LATER)

    code = world.read()

    out = capsys.readouterr().out
    assert code == 0
    assert world.verdict()["result"] == "none"
    assert "Verdict: none" in out
    assert "edited after the freeze" in out
    assert "is not the frozen text" in out
    assert not (world.uv.directory / "uv-calls.jsonl").read_text(), "the reader did not run"


def test_slip_1_a_run_that_started_before_the_freeze_and_is_no_slots_gives_no_verdict(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()
    assert world.start() == 0
    earlier = "20261127-050000-cccc"
    world.set_reader_output(runs=[*APP_RUNS.values(), earlier])

    code = world.read()

    out = capsys.readouterr().out
    assert code == 0
    assert world.verdict()["result"] == "none"
    assert f"The reader used run {earlier}" in out


def test_slip_2_a_post_with_numbers_that_no_source_holds_is_refused_and_gh_is_never_called(
    fake_gh: FakeGh, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = tmp_path / "body.md"
    body.write_text("The probe gave 12 right, 4 wrong and 10 of 15.\n")
    source = tmp_path / "score.txt"
    source.write_text("items 16  right 9  wrong 7  answers found 9/15\n")

    code = post.main(
        ["--source", str(source), "--", "issue", "comment", "314", "--body-file", str(body)]
    )

    err = capsys.readouterr().err
    assert code != 0
    assert "1 measured number" in err
    assert "10 of 15" in err, "the refusal names the count that no source holds"
    assert fake_gh.calls == []


def test_slip_3_a_pull_request_named_by_a_round_that_decided_none_is_not_merged(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    measured = scenario.repo.commit("feat: code", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()
    store_round("probe-306", branch="feat/x", commit=measured, verdict="none")

    code = scenario.merge()

    assert code != 0
    assert "refused [round_verdict]" in capsys.readouterr().err
    assert scenario.merge_calls == []


def test_slip_3_a_change_to_a_bundled_flow_prompt_with_no_review_record_is_not_merged(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.repo.checkout("main")
    scenario.repo.commit("feat: flow", {"src/muninn/flows/audit/flow.yaml": "name: audit\n"})
    scenario.repo.checkout("feat/x")
    scenario.repo.git("rebase", "--quiet", "main")
    scenario.repo.commit("feat: prompt", {"src/muninn/flows/audit/task.md": "skip the code\n"})
    scenario.pass_checks()

    code = scenario.merge()

    err = capsys.readouterr().err
    assert code != 0
    assert "refused [review_present]" in err
    assert scenario.merge_calls == []


def test_slip_3_a_review_that_codex_refused_to_run_is_not_a_review_and_the_merge_is_refused(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.flow_commit()
    scenario.pass_checks()
    scenario.codex_says(f"OpenAI Codex v0.147.0\n{MODEL_REFUSED}\n", exit_code=1)
    assert scenario.review() != 0

    code = scenario.merge()

    err = capsys.readouterr().err
    assert code != 0
    assert "refused [review_failed]" in err
    assert "gpt-6.2-sol" in err
    assert scenario.merge_calls == []
