from pathlib import Path

import pytest

from devgates.merge_rules import RULES
from gates.fake_gh import FakeGh
from gates.pstack_support import SESSION_VARIABLE, write_record
from gates.test_merge_command import Scenario
from gates.test_merge_repo import lines


@pytest.fixture
def scenario(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> Scenario:
    found = Scenario(tmp_path, fake_gh, monkeypatch, "feat(core): change the code")
    found.repo.commit("feat: small", {"src/muninn/core/a.py": lines(3)})
    found.pass_checks()
    return found


def test_the_rule_is_one_named_entry_of_the_table() -> None:
    assert "pstack_steps" in [rule.name for rule in RULES]


def test_a_merge_with_no_session_id_in_the_environment_passes_the_rule(scenario: Scenario) -> None:
    assert scenario.merge() == 0
    assert len(scenario.merge_calls) == 1


def test_a_session_with_no_record_is_refused_and_told_to_open_pstack(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(SESSION_VARIABLE, "session-a")

    code = scenario.merge()

    assert code != 0
    error = capsys.readouterr().err
    assert "refused [pstack_steps]" in error
    assert "devgates.pstack open" in error
    assert scenario.merge_calls == []


def test_a_record_of_another_session_does_not_cover_this_one(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch, pstack_records: Path
) -> None:
    write_record(pstack_records, "session-b", ["done"])
    monkeypatch.setenv(SESSION_VARIABLE, "session-a")

    assert scenario.merge() != 0
    assert scenario.merge_calls == []


def test_an_open_step_is_refused_and_named_with_the_commands_that_close_it(
    scenario: Scenario,
    monkeypatch: pytest.MonkeyPatch,
    pstack_records: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_record(pstack_records, "session-a", ["done", None, "skipped", None])
    monkeypatch.setenv(SESSION_VARIABLE, "session-a")

    code = scenario.merge()

    assert code != 0
    error = capsys.readouterr().err
    assert "refused [pstack_steps]" in error
    assert "step 2" in error
    assert "step 1" not in error
    assert "step 3" not in error
    assert "devgates.pstack done" in error
    assert "devgates.pstack skip" in error
    assert scenario.merge_calls == []


def test_a_record_with_every_step_done_or_skipped_lets_the_merge_through(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch, pstack_records: Path
) -> None:
    write_record(pstack_records, "session-a", ["done", "skipped", "done"])
    monkeypatch.setenv(SESSION_VARIABLE, "session-a")

    assert scenario.merge() == 0
    assert len(scenario.merge_calls) == 1


def test_a_step_before_the_merge_is_not_exempt_by_its_position(
    scenario: Scenario,
    monkeypatch: pytest.MonkeyPatch,
    pstack_records: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_record(pstack_records, "session-a", ["done", "skipped", "done", None])
    monkeypatch.setenv(SESSION_VARIABLE, "session-a")

    code = scenario.merge()

    assert code != 0
    error = capsys.readouterr().err
    assert "refused [pstack_steps]" in error
    assert "step 4" in error
    assert scenario.merge_calls == []


def test_a_record_with_one_unmarked_step_is_refused(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch, pstack_records: Path
) -> None:
    write_record(pstack_records, "session-a", [None])
    monkeypatch.setenv(SESSION_VARIABLE, "session-a")

    assert scenario.merge() != 0
    assert scenario.merge_calls == []


def test_steps_marked_later_let_the_merge_through_whatever_their_position(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch, pstack_records: Path
) -> None:
    write_record(pstack_records, "session-a", ["done", "later", "skipped", "later"])
    monkeypatch.setenv(SESSION_VARIABLE, "session-a")

    assert scenario.merge() == 0
    assert len(scenario.merge_calls) == 1


def test_a_refusal_names_the_later_mark_among_the_ways_to_close_a_step(
    scenario: Scenario,
    monkeypatch: pytest.MonkeyPatch,
    pstack_records: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_record(pstack_records, "session-a", ["done", None])
    monkeypatch.setenv(SESSION_VARIABLE, "session-a")

    scenario.merge()

    assert "devgates.pstack later" in capsys.readouterr().err
