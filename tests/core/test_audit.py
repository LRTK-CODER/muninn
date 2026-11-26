import re
import time

import pytest

from muninn.core import audit as core_audit
from muninn.core.audit import (
    NOT_RUN,
    OUTPUT_CAP_BYTES,
    ScriptRun,
    confirmed_problems,
    fingerprint_problems,
    unfinished_unit_problems,
)
from muninn.core.results import RESULT_SCHEMAS, AuditOutput, parse_result
from muninn.core.skills import skill_path


def unit(coverage_id: str, *fingerprints: str) -> dict[str, object]:
    return {"coverage_id": coverage_id, "result_fingerprints": list(fingerprints)}


def record(fingerprint: str) -> dict[str, str]:
    return {"verdict": "confirmed", "fingerprint": fingerprint}


def test_a_script_run_passes_only_on_exit_code_zero() -> None:
    assert ScriptRun(exit_code=0, output="PASS").passed
    assert not ScriptRun(exit_code=1, output="FAIL").passed
    assert not ScriptRun(exit_code=-1, output="").passed


def test_a_script_run_did_not_run_only_below_exit_code_zero() -> None:
    assert ScriptRun(exit_code=NOT_RUN, output="no node").did_not_run
    assert not ScriptRun(exit_code=0, output="PASS").did_not_run
    assert not ScriptRun(exit_code=1, output="FAIL").did_not_run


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


def status_unit(coverage_id: str, status: str) -> dict[str, object]:
    return {"coverage_id": coverage_id, "status": status}


def test_an_empty_ledger_is_a_problem_in_a_complete_run() -> None:
    problems = unfinished_unit_problems([])

    assert len(problems) == 1
    assert "at least one coverage unit" in problems[0]
    assert "incomplete_reason" in problems[0]


def test_a_planned_or_in_progress_unit_is_named_with_what_to_do() -> None:
    units = [
        status_unit("u1", "planned"),
        status_unit("u2", "in_progress"),
        status_unit("u3", "candidate"),
        status_unit("u4", "deferred"),
        status_unit("u5", "complete"),
    ]

    problems = unfinished_unit_problems(units)

    assert len(problems) == 2
    assert "u1" in problems[0]
    assert "planned" in problems[0]
    assert "u2" in problems[1]
    assert "in_progress" in problems[1]
    for problem in problems:
        assert "deferred" in problem
        assert "incomplete_reason" in problem


def test_an_unfinished_unit_without_a_coverage_id_is_named_by_position() -> None:
    problems = unfinished_unit_problems([status_unit("u1", "candidate"), {"status": "planned"}])

    assert len(problems) == 1
    assert "position 1" in problems[0]


@pytest.mark.parametrize(
    "units",
    [None, "units", {}, {"status": "planned"}, [1, None, "x", {"status": 5}, {"coverage_id": 3}]],
)
def test_unfinished_unit_problems_never_raise_on_malformed_shapes(units: object) -> None:
    assert isinstance(unfinished_unit_problems(units), list)


def test_unfinished_unit_problems_are_capped_with_a_count_of_the_rest() -> None:
    units = [status_unit(f"u{index}", "planned") for index in range(25)]

    problems = unfinished_unit_problems(units)

    assert len(problems) == 21
    assert "u19" in problems[19]
    assert "u20" not in " ".join(problems[:20])
    assert "5 more" in problems[20]


def test_fingerprint_problems_are_capped_with_a_count_of_the_rest() -> None:
    records = [record(f"lost-{index}") for index in range(23)]

    problems = fingerprint_problems(records, [], complete=True)

    assert len(problems) == 21
    assert "lost-19" in problems[19]
    assert "3 more" in problems[20]


def test_twenty_problems_have_no_count_sentence() -> None:
    records = [record(f"lost-{index}") for index in range(20)]

    assert len(fingerprint_problems(records, [], complete=True)) == 20


def test_a_confirmed_record_without_a_string_fingerprint_is_named_by_position() -> None:
    problems = confirmed_problems(
        [{"verdict": "rejected"}, {"verdict": "confirmed", "fingerprint": 3}]
    )

    assert len(problems) == 1
    assert "at position 1" in problems[0]


@pytest.mark.parametrize(
    "records", [None, {"verdict": "confirmed"}, [1, "x", None, {"verdict": ["confirmed"]}]]
)
def test_malformed_records_give_no_confirmed_problem(records: object) -> None:
    assert confirmed_problems(records) == []


def test_the_confirmed_problems_are_capped() -> None:
    problems = confirmed_problems([record(f"fp-{index}") for index in range(25)])

    assert len(problems) == 21
    assert "fp-0" in problems[0]
    assert "5 more problems" in problems[-1]


def owned(coverage_id: str, agent_id: str | None, *attempts: str) -> dict[str, object]:
    return {
        "coverage_id": coverage_id,
        "agent_id": agent_id,
        "attempts": [{"agent_id": earlier} for earlier in attempts],
    }


@pytest.mark.parametrize(
    "agent_id",
    ["hunter-1", "a", "0", "a_b-c", "x" * 64, "conn", "com0", "lpt10", "nulls"],
)
def test_a_canonical_lowercase_agent_id_is_accepted(agent_id: str) -> None:
    assert core_audit.is_agent_id(agent_id)


REFUSED_AGENT_IDS = ["", "Hunter-1", "hunter 1", "hunter/1", "../x", "-a", "_a", "x" * 65]
REFUSED_AGENT_IDS += [
    "a\n",
    "caf\u00e9",
    "con",
    "prn",
    "aux",
    "nul",
    "com1",
    "com9",
    "lpt1",
    "lpt9",
]


@pytest.mark.parametrize("agent_id", REFUSED_AGENT_IDS)
def test_an_agent_id_the_skill_would_refuse_is_refused(agent_id: str) -> None:
    assert not core_audit.is_agent_id(agent_id)


def skill_pattern(name: str) -> str:
    source = (skill_path("security-audit") / "validate-coverage-ledger.cjs").read_text("utf-8")
    found = re.search(rf"^const {name} = /(.*)/;$", source, re.MULTILINE)
    assert found is not None
    return found.group(1)


def test_the_agent_id_rule_is_the_skills_rule() -> None:
    assert core_audit.AGENT_ID_PATTERN.pattern == skill_pattern("AGENT_ID_PATTERN")
    assert core_audit.RESERVED_AGENT_ID.pattern == skill_pattern("WINDOWS_RESERVED_AGENT_ID")


def test_a_unit_whose_agent_was_started_has_no_problem() -> None:
    units = [owned("u1", "hunter-1"), owned("u2", "hunter-2", "hunter-1")]

    assert core_audit.agent_id_problems(units, {"hunter-1", "hunter-2"}) == []


@pytest.mark.parametrize("status", ["planned", "deferred", "out_of_scope"])
def test_a_unit_with_no_agent_has_no_problem(status: str) -> None:
    unit = {**owned("u1", None), "status": status}

    assert core_audit.agent_id_problems([unit, {"coverage_id": "u2"}], set()) == []


def test_a_unit_whose_agent_was_not_started_is_named_with_the_id_and_what_to_do() -> None:
    problems = core_audit.agent_id_problems(
        [owned("u1", "hunter1"), owned("u2", "hunter-2")], {"hunter-2"}
    )

    assert len(problems) == 1
    assert "u1" in problems[0]
    assert "hunter1" in problems[0]
    assert "no sub-agent was started with that agent_id" in problems[0]
    assert "spawn_subagent" in problems[0]
    assert "pass agent_id" in problems[0]
    assert "correct the ledger" in problems[0]


def test_an_agent_in_an_attempt_that_was_not_started_is_a_problem_of_its_unit() -> None:
    problems = core_audit.agent_id_problems([owned("u1", "hunter-2", "old-1")], {"hunter-2"})

    assert len(problems) == 1
    assert "u1" in problems[0]
    assert "old-1" in problems[0]
    assert "hunter-2" not in problems[0]


def test_one_unit_with_two_unstarted_agents_is_one_problem_naming_both() -> None:
    problems = core_audit.agent_id_problems(
        [owned("u1", "hunter-2", "old-1", "old-1", "old-2")], set()
    )

    assert len(problems) == 1
    assert problems[0].count("old-1") == 1
    assert all(name in problems[0] for name in ("hunter-2", "old-1", "old-2"))


def test_a_unit_without_a_coverage_id_is_named_by_position() -> None:
    problems = core_audit.agent_id_problems([owned("u1", None), {"agent_id": "ghost-1"}], set())

    assert len(problems) == 1
    assert "position 1" in problems[0]


@pytest.mark.parametrize(
    "units",
    [None, "units", {}, [1, None, "x", {"agent_id": 5}, {"agent_id": [], "attempts": "x"}]],
)
def test_agent_id_problems_never_raise_on_malformed_shapes(units: object) -> None:
    assert core_audit.agent_id_problems(units, set()) == []


def test_agent_id_problems_are_capped_with_a_count_of_the_rest() -> None:
    units = [owned(f"u{index}", f"ghost-{index}") for index in range(25)]

    problems = core_audit.agent_id_problems(units, set())

    assert len(problems) == 21
    assert "5 more" in problems[20]


def test_a_unit_with_many_unstarted_agents_names_a_few_and_counts_the_rest() -> None:
    attempts = [{"agent_id": f"hunter-{number}"} for number in range(1, 51)]
    unit = {"coverage_id": "unit-a", "agent_id": None, "attempts": attempts}

    [problem] = core_audit.agent_id_problems([unit], frozenset())

    assert "agent_id hunter-1 and agent_id hunter-2" in problem
    assert "agent_id hunter-5 and 45 more" in problem
    assert "hunter-6" not in problem
    assert len(problem) < 600


def test_a_unit_with_very_many_distinct_attempt_agents_is_checked_quickly() -> None:
    attempts = [{"agent_id": f"hunter-{number}"} for number in range(100_000)]
    unit = {"coverage_id": "unit-a", "agent_id": None, "attempts": attempts}
    started = time.perf_counter()

    [problem] = core_audit.agent_id_problems([unit], frozenset())

    assert time.perf_counter() - started < 5
    assert "and 99995 more" in problem


def test_audit_output_saves_its_model_retries_only_when_there_were_some() -> None:
    plain = audit_output()
    retried = plain.model_copy(update={"model_retries": 2})

    assert "model_retries" not in plain.to_json()
    assert retried.to_json()["model_retries"] == 2
    assert AuditOutput.from_json(retried.to_json()) == retried
    assert AuditOutput.from_json(plain.to_json()).model_retries == 0
