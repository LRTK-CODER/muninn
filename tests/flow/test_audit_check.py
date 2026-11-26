import json
import os
import shutil
import signal
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from audit_fixtures import (
    ADMIN_REFS,
    ALL_REFS,
    ROUTER_REFS,
    confirmed_record,
    ledger_unit,
    needs_validation_record,
    reassigned_ledger,
    rejected_record,
    valid_ledger,
    valid_records,
    write_output,
)
from muninn.adapters.node_scripts import NodeSkillScripts
from muninn.core.audit import AuditCheck, ScriptRun
from muninn.core.skills import skill_path
from muninn.flow.audit_check import check_audit_output

FINGERPRINTS = ("src-handler-missing-check", "src-parser-size-hypothesis", "src-router-auth-bypass")
PASSED = ScriptRun(exit_code=0, output="PASS\n")


class FakeScripts:
    def __init__(self, ledger: ScriptRun = PASSED, findings: ScriptRun = PASSED) -> None:
        self.ledger = ledger
        self.findings = findings
        self.checked: list[str] = []

    def prepare(self) -> None:
        pass

    def validate_coverage_ledger(self, path: Path) -> ScriptRun:
        self.checked.append(path.name)
        return self.ledger

    def validate_findings(self, path: Path) -> ScriptRun:
        self.checked.append(path.name)
        return self.findings

    def coverage_id(self, canonical_refs: object) -> str:
        raise AssertionError("not used")

    def sorted_ledger(self, ledger_json: str) -> str:
        raise AssertionError("not used")


class HangError(Exception):
    pass


@contextmanager
def fails_if_it_hangs(seconds: float = 5.0) -> Iterator[None]:
    def give_up(signum: int, frame: object) -> None:
        raise HangError(f"still running after {seconds:g} seconds")

    previous = signal.signal(signal.SIGALRM, give_up)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def folder_with(
    tmp_path: Path,
    records: list[dict[str, object]] | None = None,
    units: list[dict[str, object]] | None = None,
    metadata: dict[str, object] | None = None,
) -> Path:
    chosen = [needs_validation_record("src-handler-missing-check")] if records is None else records
    ledger = (
        [ledger_unit("u1", ROUTER_REFS, ("src-handler-missing-check",))] if units is None else units
    )
    return write_output(
        tmp_path / "out", ledger=json.dumps(ledger), records=chosen, metadata=metadata
    )


def test_a_complete_output_is_accepted(tmp_path: Path) -> None:
    scripts = FakeScripts()

    check = check_audit_output(folder_with(tmp_path), scripts)

    assert check.problems == []
    assert check.run_status == "complete"
    assert check.incomplete_reason is None
    assert check.records == {"confirmed": 0, "needs_validation": 1, "rejected": 0}
    assert check.ledger == PASSED
    assert check.findings == PASSED
    assert scripts.checked == ["coverage-ledger.json", "findings.json"]


def test_an_incomplete_output_with_a_reason_is_accepted(tmp_path: Path) -> None:
    folder = folder_with(
        tmp_path,
        units=[ledger_unit("u1", ROUTER_REFS, ("src-handler-missing-check", "unvalidated"))],
        metadata={"run_status": "incomplete", "incomplete_reason": "validation_budget_exhausted"},
    )

    check = check_audit_output(folder, FakeScripts())

    assert check.problems == []
    assert check.run_status == "incomplete"
    assert check.incomplete_reason == "validation_budget_exhausted"


@pytest.mark.parametrize("name", ["coverage-ledger.json", "findings.json", "run-metadata.json"])
def test_a_missing_file_is_named(tmp_path: Path, name: str) -> None:
    folder = folder_with(tmp_path)
    (folder / name).unlink()

    check = check_audit_output(folder, FakeScripts())

    assert [problem for problem in check.problems if name in problem]
    assert check.problems


def test_a_missing_ledger_or_findings_file_has_no_validator_run(tmp_path: Path) -> None:
    folder = folder_with(tmp_path)
    (folder / "findings.json").unlink()
    (folder / "coverage-ledger.json").unlink()

    check = check_audit_output(folder, FakeScripts())

    assert check.ledger is None
    assert check.findings is None


INCOMPLETE: dict[str, object] = {
    "run_status": "incomplete",
    "incomplete_reason": "no_agent_started",
}


def test_an_incomplete_run_that_stopped_before_any_agent_needs_neither_file(
    tmp_path: Path,
) -> None:
    folder = folder_with(tmp_path, metadata=INCOMPLETE)
    (folder / "coverage-ledger.json").unlink()
    (folder / "findings.json").unlink()
    scripts = FakeScripts()

    check = check_audit_output(folder, scripts)

    assert check.problems == []
    assert check.ledger is None
    assert check.findings is None
    assert check.run_status == "incomplete"
    assert check.records == {"confirmed": 0, "needs_validation": 0, "rejected": 0}
    assert scripts.checked == []


@pytest.mark.parametrize("name", ["coverage-ledger.json", "findings.json"])
def test_an_incomplete_run_may_miss_one_file_and_still_validates_the_other(
    tmp_path: Path, name: str
) -> None:
    folder = folder_with(tmp_path, metadata=INCOMPLETE)
    (folder / name).unlink()
    scripts = FakeScripts()

    check = check_audit_output(folder, scripts)

    assert check.problems == []
    assert scripts.checked == [n for n in ("coverage-ledger.json", "findings.json") if n != name]


def test_a_file_an_incomplete_run_wrote_must_still_pass(tmp_path: Path) -> None:
    folder = folder_with(tmp_path, metadata=INCOMPLETE)
    (folder / "findings.json").unlink()
    failed = ScriptRun(exit_code=1, output="ERROR: $[0].coverage_id: duplicate\n")

    check = check_audit_output(folder, FakeScripts(ledger=failed))

    assert len(check.problems) == 1
    assert "coverage-ledger.json" in check.problems[0]
    assert check.ledger == failed
    assert check.findings is None


@pytest.mark.parametrize(
    "metadata",
    [
        {"run_status": "complete"},
        {"run_status": "in_progress"},
        {"run_status": "incomplete"},
        {"run_status": "incomplete", "incomplete_reason": "  "},
        {},
    ],
)
def test_both_files_are_required_unless_the_run_is_incomplete_with_a_reason(
    tmp_path: Path, metadata: dict[str, object]
) -> None:
    folder = folder_with(tmp_path, metadata=metadata)
    (folder / "coverage-ledger.json").unlink()
    (folder / "findings.json").unlink()

    check = check_audit_output(folder, FakeScripts())

    assert [problem for problem in check.problems if "coverage-ledger.json is missing" in problem]
    assert [problem for problem in check.problems if "findings.json is missing" in problem]


def test_a_missing_run_metadata_file_is_a_problem_even_without_the_other_files(
    tmp_path: Path,
) -> None:
    folder = folder_with(tmp_path, metadata=INCOMPLETE)
    for name in ("coverage-ledger.json", "findings.json", "run-metadata.json"):
        (folder / name).unlink()

    check = check_audit_output(folder, FakeScripts())

    assert [problem for problem in check.problems if "run-metadata.json is missing" in problem]
    assert [problem for problem in check.problems if "coverage-ledger.json is missing" in problem]


def test_a_validator_that_did_not_pass_gives_its_output(tmp_path: Path) -> None:
    failed = ScriptRun(exit_code=1, output="ERROR: $[0].coverage_id: duplicate\nFAIL: 1\n")

    check = check_audit_output(folder_with(tmp_path), FakeScripts(ledger=failed))

    assert len(check.problems) == 1
    assert "coverage-ledger.json" in check.problems[0]
    assert "duplicate" in check.problems[0]
    assert check.ledger == failed


@pytest.mark.parametrize("metadata", [{"run_status": "in_progress"}, {}, {"run_status": 4}])
def test_a_run_status_that_is_not_final_is_a_problem(
    tmp_path: Path, metadata: dict[str, object]
) -> None:
    check = check_audit_output(folder_with(tmp_path, metadata=metadata), FakeScripts())

    assert len(check.problems) == 1
    assert "run_status" in check.problems[0]
    assert "'complete' or 'incomplete'" in check.problems[0]


@pytest.mark.parametrize("reason", [None, "", "   ", 3])
def test_an_incomplete_run_needs_a_reason(tmp_path: Path, reason: object) -> None:
    metadata = {"run_status": "incomplete", "incomplete_reason": reason}

    check = check_audit_output(folder_with(tmp_path, metadata=metadata), FakeScripts())

    assert len(check.problems) == 1
    assert "incomplete_reason" in check.problems[0]
    assert check.incomplete_reason is None


def test_a_record_that_no_unit_lists_is_a_problem(tmp_path: Path) -> None:
    folder = folder_with(
        tmp_path,
        records=[
            needs_validation_record("src-handler-missing-check"),
            needs_validation_record("orphan"),
        ],
        units=[ledger_unit("u1", ROUTER_REFS, ("src-handler-missing-check",))],
    )

    check = check_audit_output(folder, FakeScripts())

    assert len(check.problems) == 1
    assert "orphan" in check.problems[0]


def test_a_confirmed_record_is_a_problem_naming_its_fingerprint(tmp_path: Path) -> None:
    folder = folder_with(tmp_path, records=[confirmed_record()])

    check = check_audit_output(folder, FakeScripts())

    assert len(check.problems) == 1
    assert "src-handler-missing-check" in check.problems[0]
    assert "needs_validation" in check.problems[0]


def test_every_confirmed_record_is_named_and_the_others_are_not(tmp_path: Path) -> None:
    folder = folder_with(
        tmp_path,
        records=[confirmed_record(), confirmed_record("second"), needs_validation_record("third")],
        units=[ledger_unit("u1", ROUTER_REFS, ("src-handler-missing-check", "second", "third"))],
    )

    check = check_audit_output(folder, FakeScripts())

    assert len(check.problems) == 2
    assert "src-handler-missing-check" in check.problems[0]
    assert "second" in check.problems[1]
    assert not [problem for problem in check.problems if "third" in problem]


def test_a_confirmed_record_of_an_incomplete_run_is_a_problem(tmp_path: Path) -> None:
    folder = folder_with(tmp_path, records=[confirmed_record()], metadata=INCOMPLETE)

    check = check_audit_output(folder, FakeScripts())

    assert len(check.problems) == 1
    assert "src-handler-missing-check" in check.problems[0]


def test_a_unit_fingerprint_without_a_record_is_a_problem_when_complete(tmp_path: Path) -> None:
    units = [ledger_unit("u1", ROUTER_REFS, ("src-handler-missing-check", "unvalidated"))]

    check = check_audit_output(folder_with(tmp_path, units=units), FakeScripts())

    assert len(check.problems) == 1
    assert "unvalidated" in check.problems[0]


def test_a_complete_run_with_an_unfinished_unit_is_a_problem(tmp_path: Path) -> None:
    units = [
        ledger_unit("u1", ROUTER_REFS, ("src-handler-missing-check",)),
        ledger_unit("u2", ADMIN_REFS),
    ]

    check = check_audit_output(folder_with(tmp_path, units=units), FakeScripts())

    assert len(check.problems) == 1
    assert "u2" in check.problems[0]
    assert "deferred" in check.problems[0]


def test_a_complete_run_with_an_empty_ledger_is_a_problem(tmp_path: Path) -> None:
    check = check_audit_output(folder_with(tmp_path, records=[], units=[]), FakeScripts())

    assert len(check.problems) == 1
    assert "at least one coverage unit" in check.problems[0]


def test_an_incomplete_run_may_keep_unfinished_units_and_an_empty_ledger(tmp_path: Path) -> None:
    for units in ([ledger_unit("u2", ADMIN_REFS)], []):
        folder = folder_with(tmp_path, records=[], units=units, metadata=INCOMPLETE)

        assert check_audit_output(folder, FakeScripts()).problems == []


def test_unreadable_json_gives_problems_and_no_exception(tmp_path: Path) -> None:
    folder = folder_with(tmp_path)
    (folder / "findings.json").write_text("{not json", encoding="utf-8")
    (folder / "run-metadata.json").write_text("[1]", encoding="utf-8")

    check = check_audit_output(folder, FakeScripts())

    assert check.records == {"confirmed": 0, "needs_validation": 0, "rejected": 0}
    assert [problem for problem in check.problems if "run-metadata.json" in problem]


def test_json_nested_too_deep_to_parse_gives_no_exception(tmp_path: Path) -> None:
    folder = folder_with(tmp_path)
    (folder / "findings.json").write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")

    check = check_audit_output(folder, FakeScripts())

    assert check.records == {"confirmed": 0, "needs_validation": 0, "rejected": 0}


def every_verdict() -> list[dict[str, object]]:
    return [confirmed_record(), needs_validation_record(), rejected_record()]


def test_records_are_counted_per_verdict(tmp_path: Path) -> None:
    folder = folder_with(tmp_path, records=every_verdict(), units=[])

    check = check_audit_output(folder, FakeScripts())

    assert check.records == {"confirmed": 1, "needs_validation": 1, "rejected": 1}


NOT_REGULAR = "in the output folder is not a regular file; write it as a plain file."


@pytest.mark.parametrize("name", ["coverage-ledger.json", "findings.json", "run-metadata.json"])
def test_a_fifo_is_a_problem_and_is_never_opened(tmp_path: Path, name: str) -> None:
    folder = folder_with(tmp_path)
    (folder / name).unlink()
    os.mkfifo(folder / name)
    scripts = FakeScripts()

    with fails_if_it_hangs():
        check = check_audit_output(folder, scripts)

    assert f"{name} {NOT_REGULAR}" in check.problems
    assert name not in scripts.checked


@pytest.mark.parametrize("name", ["coverage-ledger.json", "findings.json", "run-metadata.json"])
def test_a_symlink_is_a_problem_and_is_not_followed(tmp_path: Path, name: str) -> None:
    folder = folder_with(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_bytes((folder / name).read_bytes())
    (folder / name).unlink()
    (folder / name).symlink_to(outside)
    scripts = FakeScripts()

    check = check_audit_output(folder, scripts)

    assert f"{name} {NOT_REGULAR}" in check.problems
    assert name not in scripts.checked
    if name == "run-metadata.json":
        assert check.run_status is None
    if name == "findings.json":
        assert check.records == {"confirmed": 0, "needs_validation": 0, "rejected": 0}


def test_a_directory_with_a_file_name_is_a_problem(tmp_path: Path) -> None:
    folder = folder_with(tmp_path)
    (folder / "findings.json").unlink()
    (folder / "findings.json").mkdir()
    scripts = FakeScripts()

    check = check_audit_output(folder, scripts)

    assert f"findings.json {NOT_REGULAR}" in check.problems
    assert "findings.json" not in scripts.checked


def test_a_file_over_five_mebibytes_is_validated_but_not_read_for_the_counts_and_is_a_problem(
    tmp_path: Path,
) -> None:
    folder = folder_with(tmp_path)
    huge = {**confirmed_record(), "description": "x" * (5 * 1024 * 1024)}
    (folder / "findings.json").write_text(json.dumps([huge]), encoding="utf-8")
    scripts = FakeScripts()

    check = check_audit_output(folder, scripts)

    assert "findings.json" in scripts.checked
    assert check.records == {"confirmed": 0, "needs_validation": 0, "rejected": 0}
    assert len(unreadable_problems(check, "findings.json")) == 1
    assert len(check.problems) == 1


@pytest.fixture
def real() -> NodeSkillScripts:
    if shutil.which("node") is None:
        pytest.skip("needs Node.js on PATH")
    return NodeSkillScripts(skill_path("security-audit"))


def test_a_valid_output_passes_the_real_validators(tmp_path: Path, real: NodeSkillScripts) -> None:
    folder = write_output(
        tmp_path / "out", ledger=valid_ledger(real, FINGERPRINTS), records=valid_records()
    )

    check = check_audit_output(folder, real)

    assert check.problems == []
    assert check.ledger is not None
    assert check.ledger.passed
    assert check.findings is not None
    assert check.findings.passed
    assert check.records == {"confirmed": 0, "needs_validation": 2, "rejected": 1}


def test_a_broken_output_fails_the_real_validators(tmp_path: Path, real: NodeSkillScripts) -> None:
    records = valid_records()
    del records[0]["claimed_root_cause"]
    folder = write_output(
        tmp_path / "out", ledger=valid_ledger(real, FINGERPRINTS), records=records
    )

    check = check_audit_output(folder, real)

    assert len(check.problems) == 1
    assert "findings.json" in check.problems[0]
    assert "claimed_root_cause" in check.problems[0]


HUGE_NUMBER = "1" * 5000


def unreadable_problems(check: AuditCheck, name: str) -> list[str]:
    return [
        problem for problem in check.problems if name in problem and "could not read" in problem
    ]


def test_a_findings_file_the_validator_passes_but_python_cannot_parse_is_a_problem(
    tmp_path: Path, real: NodeSkillScripts
) -> None:
    folder = write_output(
        tmp_path / "out",
        ledger=valid_ledger(real, FINGERPRINTS),
        records=[confirmed_record(), needs_validation_record(), rejected_record()],
    )
    text = (folder / "findings.json").read_text(encoding="utf-8")
    earlier = f'"verdict": {HUGE_NUMBER}, "verdict": "confirmed"'
    (folder / "findings.json").write_text(
        text.replace('"verdict": "confirmed"', earlier, 1), encoding="utf-8"
    )

    check = check_audit_output(folder, real)

    assert check.findings is not None
    assert check.findings.passed
    assert len(unreadable_problems(check, "findings.json")) == 1


def test_a_ledger_file_the_validator_passes_but_python_cannot_parse_is_a_problem(
    tmp_path: Path, real: NodeSkillScripts
) -> None:
    folder = write_output(
        tmp_path / "out", ledger=valid_ledger(real, FINGERPRINTS), records=valid_records()
    )
    text = (folder / "coverage-ledger.json").read_text(encoding="utf-8")
    earlier = f'"status": {HUGE_NUMBER}, "status": "candidate"'
    (folder / "coverage-ledger.json").write_text(
        text.replace('"status": "candidate"', earlier, 1), encoding="utf-8"
    )

    check = check_audit_output(folder, real)

    assert check.ledger is not None
    assert check.ledger.passed
    assert len(unreadable_problems(check, "coverage-ledger.json")) == 1


@pytest.mark.parametrize("name", ["coverage-ledger.json", "findings.json"])
def test_a_file_over_the_read_limit_that_a_validator_passed_is_a_problem(
    tmp_path: Path, name: str
) -> None:
    folder = folder_with(tmp_path)
    with (folder / name).open("a", encoding="utf-8") as handle:
        handle.write(" " * (5 * 1024 * 1024))

    check = check_audit_output(folder, FakeScripts())

    assert len(unreadable_problems(check, name)) == 1


@pytest.mark.parametrize("name", ["coverage-ledger.json", "findings.json"])
def test_an_unreadable_file_that_the_validator_rejected_gets_only_the_validators_problem(
    tmp_path: Path, name: str
) -> None:
    folder = folder_with(tmp_path)
    (folder / name).write_text("{not json", encoding="utf-8")
    failed = ScriptRun(exit_code=1, output="ERROR: not json\n")
    scripts = (
        FakeScripts(ledger=failed)
        if name == "coverage-ledger.json"
        else FakeScripts(findings=failed)
    )

    check = check_audit_output(folder, scripts)

    assert len(check.problems) == 1
    assert "did not pass" in check.problems[0]
    assert name in check.problems[0]


@pytest.mark.parametrize("name", ["coverage-ledger.json", "findings.json"])
def test_an_unreadable_file_that_an_incomplete_run_never_wrote_is_no_problem(
    tmp_path: Path, name: str
) -> None:
    folder = folder_with(tmp_path, metadata=INCOMPLETE)
    (folder / name).unlink()

    check = check_audit_output(folder, FakeScripts())

    assert unreadable_problems(check, name) == []


STARTED = {"hunter-1"}


def test_a_ledger_unit_whose_agent_was_started_passes(tmp_path: Path) -> None:
    check = check_audit_output(folder_with(tmp_path), FakeScripts(), started_agent_ids=STARTED)

    assert check.problems == []


def test_a_ledger_unit_whose_agent_was_not_started_is_a_problem(tmp_path: Path) -> None:
    check = check_audit_output(folder_with(tmp_path), FakeScripts(), started_agent_ids={"hunter-2"})

    [problem] = check.problems
    assert "u1" in problem
    assert "hunter-1" in problem
    assert "spawn_subagent" in problem


def test_with_no_set_of_started_agents_the_rule_is_off(tmp_path: Path) -> None:
    check = check_audit_output(folder_with(tmp_path), FakeScripts(), started_agent_ids=None)

    assert check.problems == []


def test_an_incomplete_run_is_held_to_the_rule_too(tmp_path: Path) -> None:
    folder = folder_with(
        tmp_path, metadata={"run_status": "incomplete", "incomplete_reason": "budget"}
    )

    check = check_audit_output(folder, FakeScripts(), started_agent_ids=set())

    [problem] = check.problems
    assert "hunter-1" in problem


def test_a_unit_that_no_agent_owns_passes_the_rule(tmp_path: Path) -> None:
    folder = folder_with(
        tmp_path,
        records=[],
        units=[ledger_unit("u1", ROUTER_REFS)],
        metadata={"run_status": "incomplete", "incomplete_reason": "budget"},
    )

    check = check_audit_output(folder, FakeScripts(), started_agent_ids=set())

    assert check.problems == []


def test_an_agent_of_an_archived_attempt_that_was_not_started_is_a_problem(
    tmp_path: Path, real: NodeSkillScripts
) -> None:
    folder = write_output(
        tmp_path / "out",
        ledger=reassigned_ledger(real, FINGERPRINTS, "old-1"),
        records=valid_records(),
    )

    started = {"hunter-1", "hunter-2", "old-1"}
    assert check_audit_output(folder, real, started_agent_ids=started).problems == []
    check = check_audit_output(folder, real, started_agent_ids=started - {"old-1"})

    [problem] = check.problems
    assert real.coverage_id(ALL_REFS[0]) in problem
    assert "old-1" in problem
    assert "hunter" not in problem


def test_with_open_work_left_out_a_complete_run_with_an_unfinished_unit_is_no_problem(
    tmp_path: Path,
) -> None:
    units = [
        ledger_unit("u1", ROUTER_REFS, ("src-handler-missing-check",)),
        ledger_unit("u2", ADMIN_REFS),
    ]

    check = check_audit_output(
        folder_with(tmp_path, units=units), FakeScripts(), open_work_is_not_a_problem=True
    )

    assert check.problems == []
    assert check.run_status == "complete"


def test_with_open_work_left_out_a_complete_run_with_an_empty_ledger_is_no_problem(
    tmp_path: Path,
) -> None:
    check = check_audit_output(
        folder_with(tmp_path, records=[], units=[]), FakeScripts(), open_work_is_not_a_problem=True
    )

    assert check.problems == []


def test_with_open_work_left_out_a_unit_fingerprint_without_a_record_is_no_problem_when_complete(
    tmp_path: Path,
) -> None:
    units = [ledger_unit("u1", ROUTER_REFS, ("src-handler-missing-check", "unvalidated"))]

    check = check_audit_output(
        folder_with(tmp_path, units=units), FakeScripts(), open_work_is_not_a_problem=True
    )

    assert check.problems == []


def test_with_open_work_left_out_a_record_that_no_unit_lists_is_still_a_problem(
    tmp_path: Path,
) -> None:
    folder = folder_with(
        tmp_path,
        records=[
            needs_validation_record("src-handler-missing-check"),
            needs_validation_record("orphan"),
        ],
        units=[ledger_unit("u1", ROUTER_REFS, ("src-handler-missing-check",))],
    )

    check = check_audit_output(folder, FakeScripts(), open_work_is_not_a_problem=True)

    assert len(check.problems) == 1
    assert "orphan" in check.problems[0]


def test_with_open_work_left_out_a_confirmed_record_is_still_a_problem(tmp_path: Path) -> None:
    folder = folder_with(tmp_path, records=[confirmed_record()])

    check = check_audit_output(folder, FakeScripts(), open_work_is_not_a_problem=True)

    assert len(check.problems) == 1
    assert "src-handler-missing-check" in check.problems[0]


def test_with_open_work_left_out_an_agent_that_was_not_started_is_still_a_problem(
    tmp_path: Path,
) -> None:
    check = check_audit_output(
        folder_with(tmp_path), FakeScripts(), set(), open_work_is_not_a_problem=True
    )

    assert len(check.problems) == 1
    assert "agent_id hunter-1" in check.problems[0]


def test_with_open_work_left_out_a_validator_that_fails_is_still_a_problem(tmp_path: Path) -> None:
    failed = ScriptRun(exit_code=1, output="ERROR: $[0].coverage_id: duplicate\n")

    check = check_audit_output(
        folder_with(tmp_path), FakeScripts(ledger=failed), open_work_is_not_a_problem=True
    )

    assert len(check.problems) == 1
    assert "coverage-ledger.json" in check.problems[0]


def test_with_open_work_left_out_a_missing_run_metadata_file_is_still_a_problem(
    tmp_path: Path,
) -> None:
    folder = folder_with(tmp_path)
    (folder / "run-metadata.json").unlink()

    check = check_audit_output(folder, FakeScripts(), open_work_is_not_a_problem=True)

    assert check.problems == [
        "run-metadata.json is missing from the output folder; write it there."
    ]


def test_with_open_work_left_out_a_complete_run_still_needs_the_findings_file(
    tmp_path: Path,
) -> None:
    folder = folder_with(tmp_path)
    (folder / "findings.json").unlink()

    check = check_audit_output(folder, FakeScripts(), open_work_is_not_a_problem=True)

    assert len(check.problems) == 1
    assert "findings.json is missing" in check.problems[0]


@pytest.mark.parametrize("metadata", [None, INCOMPLETE])
def test_with_open_work_left_out_an_absent_ledger_is_no_problem_whatever_the_status(
    tmp_path: Path, metadata: dict[str, object] | None
) -> None:
    folder = folder_with(tmp_path, records=[], metadata=metadata)
    (folder / "coverage-ledger.json").unlink()
    scripts = FakeScripts()

    check = check_audit_output(folder, scripts, open_work_is_not_a_problem=True)

    assert check.problems == []
    assert check.ledger is None
    assert scripts.checked == ["findings.json"]


def test_without_the_flag_an_absent_ledger_of_a_complete_run_is_a_problem(tmp_path: Path) -> None:
    folder = folder_with(tmp_path, records=[])
    (folder / "coverage-ledger.json").unlink()

    check = check_audit_output(folder, FakeScripts())

    assert [problem for problem in check.problems if "coverage-ledger.json is missing" in problem]


def test_with_open_work_left_out_a_ledger_that_is_present_must_still_pass(tmp_path: Path) -> None:
    failed = ScriptRun(exit_code=1, output="ERROR: $[0].coverage_id: duplicate\n")

    check = check_audit_output(
        folder_with(tmp_path), FakeScripts(ledger=failed), open_work_is_not_a_problem=True
    )

    assert len(check.problems) == 1
    assert "coverage-ledger.json" in check.problems[0]


def test_with_open_work_left_out_a_ledger_that_is_not_a_regular_file_is_still_a_problem(
    tmp_path: Path,
) -> None:
    folder = folder_with(tmp_path, records=[])
    (folder / "coverage-ledger.json").unlink()
    (folder / "coverage-ledger.json").mkdir()

    check = check_audit_output(folder, FakeScripts(), open_work_is_not_a_problem=True)

    assert [problem for problem in check.problems if "not a regular file" in problem]


def test_with_open_work_left_out_the_check_is_unchanged_for_an_incomplete_run(
    tmp_path: Path,
) -> None:
    units = [ledger_unit("u2", ADMIN_REFS)]
    folder = folder_with(tmp_path, records=[], units=units, metadata=INCOMPLETE)

    assert check_audit_output(folder, FakeScripts(), open_work_is_not_a_problem=True).problems == []
