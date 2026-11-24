import pytest

from muninn.core.audit import OUTPUT_CAP_BYTES, ScriptRun, fingerprint_problems
from muninn.core.results import RESULT_SCHEMAS, AuditOutput, parse_result


def unit(coverage_id: str, *fingerprints: str) -> dict[str, object]:
    return {"coverage_id": coverage_id, "result_fingerprints": list(fingerprints)}


def record(fingerprint: str) -> dict[str, str]:
    return {"verdict": "confirmed", "fingerprint": fingerprint}


def test_a_script_run_passes_only_on_exit_code_zero() -> None:
    assert ScriptRun(exit_code=0, output="PASS").passed
    assert not ScriptRun(exit_code=1, output="FAIL").passed
    assert not ScriptRun(exit_code=-1, output="").passed


def test_captured_output_is_stdout_then_stderr_and_cut_at_the_cap() -> None:
    run = ScriptRun.capture(1, b"out\n", b"err\n")
    assert run.output == "out\nerr\n"

    long = ScriptRun.capture(0, b"x" * (OUTPUT_CAP_BYTES + 10), b"tail")
    assert len(long.output) == OUTPUT_CAP_BYTES
    assert "tail" not in long.output


def test_captured_output_with_invalid_bytes_is_still_text() -> None:
    assert ScriptRun.capture(0, b"a\xffb", b"").output == "a�b"


def test_matching_fingerprints_give_no_problem_in_a_complete_run() -> None:
    assert (
        fingerprint_problems(
            [record("a"), record("b")], [unit("u1", "a"), unit("u2", "b")], complete=True
        )
        == []
    )


def test_a_record_that_no_unit_lists_is_a_problem_in_every_run() -> None:
    for complete in (True, False):
        problems = fingerprint_problems(
            [record("a"), record("lost")], [unit("u1", "a")], complete=complete
        )

        assert len(problems) == 1
        assert "lost" in problems[0]
        assert "result_fingerprints" in problems[0]


def test_a_record_listed_only_in_an_archived_attempt_is_not_a_problem() -> None:
    reopened = {
        "coverage_id": "u1",
        "result_fingerprints": [],
        "attempts": [{"result_fingerprints": ["earlier"]}, "not an attempt", {"wave": 1}],
    }

    assert fingerprint_problems([record("earlier")], [reopened], complete=True) == []


def test_an_archived_fingerprint_needs_no_record() -> None:
    reopened = {
        "coverage_id": "u1",
        "result_fingerprints": [],
        "attempts": [{"result_fingerprints": ["dropped"]}],
    }

    assert fingerprint_problems([], [reopened], complete=True) == []


def test_a_unit_fingerprint_without_a_record_is_a_problem_only_when_complete() -> None:
    units = [unit("u1", "a"), unit("u2", "unvalidated")]

    problems = fingerprint_problems([record("a")], units, complete=True)

    assert len(problems) == 1
    assert "u2" in problems[0]
    assert "unvalidated" in problems[0]
    assert fingerprint_problems([record("a")], units, complete=False) == []


@pytest.mark.parametrize(
    ("records", "units"),
    [
        (None, None),
        ({"verdict": "confirmed"}, "units"),
        ([1, "x", None, {"fingerprint": 3}], [None, 4, {"result_fingerprints": "a"}]),
        ([record("a")], [{"coverage_id": 5, "result_fingerprints": ["a", 7]}]),
    ],
)
def test_malformed_shapes_never_raise(records: object, units: object) -> None:
    for complete in (True, False):
        assert isinstance(fingerprint_problems(records, units, complete=complete), list)


def test_a_unit_without_a_string_coverage_id_is_named_by_position() -> None:
    problems = fingerprint_problems(
        [], [{"coverage_id": 5, "result_fingerprints": ["a"]}], complete=True
    )

    assert "position 0" in problems[0]


def audit_output() -> AuditOutput:
    return AuditOutput(
        run_status="incomplete",
        incomplete_reason="validation_budget_exhausted",
        records={"confirmed": 1, "needs_validation": 0, "rejected": 2},
        subagents=7,
        ledger=ScriptRun(exit_code=0, output="PASS: 3 coverage units valid\n"),
        findings=ScriptRun(exit_code=0, output="PASS: 3 findings valid\n"),
        files=["REPORT.md", "coverage-ledger.json", "findings.json"],
    )


def test_audit_output_round_trips_through_json() -> None:
    result = audit_output()

    saved = result.to_json()

    assert saved["schema"] == "audit-output/1"
    assert AuditOutput.from_json(saved) == result


def test_audit_output_is_a_registered_schema_that_cannot_merge_passes() -> None:
    saved = audit_output().to_json()

    assert RESULT_SCHEMAS["audit-output"] is AuditOutput
    assert AuditOutput.merges_passes is False
    assert parse_result(saved) == audit_output()
    assert audit_output().for_later_nodes() == saved


def test_audit_output_may_have_no_ledger_and_no_findings_run() -> None:
    result = AuditOutput(
        run_status="incomplete",
        incomplete_reason="no_agent_started",
        records={"confirmed": 0, "needs_validation": 0, "rejected": 0},
        subagents=0,
        ledger=None,
        findings=None,
        files=["run-metadata.json"],
    )

    assert AuditOutput.from_json(result.to_json()) == result
