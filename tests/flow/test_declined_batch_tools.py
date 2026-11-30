import json
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from test_declined_audit import MESSAGE, declined_turn
from test_hunt_units import agent_of, covers, flow, hunt, start, statuses
from test_hunt_units import clock as running_clock  # noqa: F401
from test_hunting_audit import (
    AGENT_COMPLETE,
    INCOMPLETE,
    metadata_of,
    passes_the_validators,
    writes,
)
from test_hunting_time import Clock
from test_running_audit_nodes import (
    SCRIPTS,
    Env,
    calls,
    ledger_of_run,
    seeded_three,
    stops_open,
    tool_reply,
)
from test_running_audit_nodes import env as running_env  # noqa: F401
from test_verifier_tools import (
    FIRST,
    SECOND,
    THIRD,
    hunted,
    put_records,
    recorded,
    reply_to,
    says_verdict,
    says_verified,
    scripted,
    summary_lines,
    verify,
    verify_records,
)
from test_verifier_tools import start as start_verifiers

from audit_fixtures import (
    ALL_REFS,
    BILLING_REFS,
    needs_node,
    needs_validation_record,
    new_unit_arguments,
)
from muninn.adapters.node_scripts import NodeSkillScripts
from muninn.core.audit import ScriptRun
from muninn.core.errors import ModelCallError
from muninn.core.models import Run, RunStatus, SubagentStatus
from muninn.core.results import AuditOutput
from muninn.flow.audit import MAX_ERROR_CHARACTERS
from muninn.flow.audit_check import check_audit_output
from muninn.flow.failed_calls import ModelDeclinedError
from muninn.flow.hunters import NO_UNIT, RETRY_NOTE

HUNTER_TAIL = (
    "A unit whose hunter the API declined is deferred with the decline as its reason. muninn "
    "does not start a hunter for it again; plan it again with update_unit only when the task "
    "for it changes."
)
VERIFIER_TAIL = (
    "A verifier the API declined is not run again by muninn: a fresh verifier would be sent the "
    "same task."
)
FAILED = "API call failed: the model is overloaded"


@pytest.fixture
def env(running_env: Env) -> Env:  # noqa: F811
    return running_env


@pytest.fixture
def clock(running_clock: Clock) -> Clock:  # noqa: F811
    return running_clock


def declines(
    agent: str, *, failing: str | None = None
) -> Callable[[Sequence[BaseMessage]], AIMessage]:
    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        who = agent_of(messages)
        if who == agent:
            return declined_turn(messages)
        if who == failing:
            raise ModelCallError(FAILED)
        return covers(messages)

    return answer


def part_of(reply: str, header: str) -> str:
    [part] = [block for block in reply.split("\n\n") if block.startswith(header)]
    return part


@needs_node
def test_hunt_units_defers_the_unit_of_a_hunter_the_api_declined_and_says_so(env: Env) -> None:
    env.script.sub = declines("hunter-2")
    env.script.main = [seeded_three, hunt(), stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = tool_reply(env, 2)
    assert part_of(reply, "u2 | hunter-2").splitlines()[1] == (
        f"error: the API declined the call of this hunter: {MESSAGE}; "
        "u2 deferred, since a new hunter would be sent the same task"
    )
    assert "planned again" not in reply
    assert RETRY_NOTE not in reply
    assert reply.splitlines().count(HUNTER_TAIL) == 1
    ledger = ledger_of_run(env, run)
    declined = next(unit for unit in ledger.values() if unit["status"] == "deferred")
    assert declined["agent_id"] is None
    [reason] = declined["unresolved"]
    assert MESSAGE in reason
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred"]
    records = {sub.agent_id: sub for sub in env.store.list_subagents(run.id, "audit")}
    assert records["hunter-2"].status is SubagentStatus.FAILED
    assert records["hunter-2"].error == MESSAGE
    assert records["hunter-1"].status is SubagentStatus.DONE
    assert records["hunter-3"].status is SubagentStatus.DONE


@needs_node
def test_a_second_call_of_hunt_units_starts_no_hunter_for_the_declined_unit(env: Env) -> None:
    env.script.sub = declines("hunter-2")
    env.script.main = [seeded_three, hunt(), hunt(), stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert tool_reply(env, 3) == NO_UNIT
    started = [sub.agent_id for sub in env.store.list_subagents(run.id, "audit")]
    assert sorted(name or "" for name in started) == ["hunter-1", "hunter-2", "hunter-3"]
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred"]


@needs_node
def test_a_declined_hunter_and_a_hunter_that_failed_otherwise_are_told_apart_in_one_reply(
    env: Env,
) -> None:
    env.script.sub = declines("hunter-2", failing="hunter-3")
    env.script.main = [seeded_three, hunt(), stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = tool_reply(env, 2)
    assert RETRY_NOTE in reply
    assert reply.splitlines().count(HUNTER_TAIL) == 1
    assert "u3 planned again with no owner" in part_of(reply, "u3 | hunter-3")
    assert "planned again" not in part_of(reply, "u2 | hunter-2")
    by_status = {unit["status"]: unit for unit in ledger_of_run(env, run).values()}
    assert by_status["planned"]["agent_id"] is None
    assert by_status["deferred"]["agent_id"] is None
    assert MESSAGE in by_status["deferred"]["unresolved"][0]
    assert sorted(statuses(env, run)) == ["covered", "deferred", "planned"]


@needs_node
def test_an_audit_with_a_unit_deferred_for_a_declined_hunter_ends_with_a_result_that_passes(
    env: Env,
) -> None:
    env.script.sub = declines("hunter-2")
    env.script.main = [
        seeded_three,
        hunt(),
        writes("architecture.md", "REPORT.md", metadata=INCOMPLETE),
    ]

    run = start(env, minutes=10)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    result = AuditOutput.from_json(saved)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", "a time limit")
    assert result.hunting is not None
    assert result.hunting.deferred_units == 0, "a decline is not the hunting time"
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert check_audit_output(output, SCRIPTS).problems == []
    passes_the_validators(env, run)
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred"]


def test_verify_candidates_names_a_verifier_the_api_declined_and_does_not_list_it_for_a_retry(
    env: Env,
) -> None:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        if fingerprint == THIRD:
            return declined_turn(messages)
        return says_verdict(messages, fingerprint)

    scripted(env, verifier=answer)

    run = start_verifiers(env, *hunted(), put_records(needs_validation_record(SECOND)), verify())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == "verify_candidates: 2 verifiers ran: 1 applied, 1 declined"
    assert summary_lines(reply)[THIRD][3] == f"declined by the API: the sub-agent failed: {MESSAGE}"
    assert reply.splitlines().count(VERIFIER_TAIL) == 1
    assert "To run a fresh verifier for these" not in reply
    assert "again with only" not in reply


def test_a_declined_verifier_is_left_out_of_the_retry_list_that_names_a_failed_one(
    env: Env,
) -> None:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        if fingerprint == FIRST:
            return declined_turn(messages)
        if fingerprint == THIRD:
            raise ModelCallError(FAILED)
        return says_verdict(messages, fingerprint)

    scripted(env, verifier=answer)

    run = start_verifiers(env, *hunted(), put_records(needs_validation_record(SECOND)), verify())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == "verify_candidates: 2 verifiers ran: 1 failed, 1 declined"
    lines = summary_lines(reply)
    assert lines[FIRST][3] == f"declined by the API: the sub-agent failed: {MESSAGE}"
    assert lines[THIRD][3] == f"failed: the sub-agent failed: {FAILED}"
    assert reply.splitlines().count(VERIFIER_TAIL) == 1
    assert (
        f"To run a fresh verifier for these, call verify_candidates again with only: {THIRD}"
        in reply.splitlines()
    )


def test_verify_records_names_a_verifier_the_api_declined_and_does_not_list_it_for_a_retry(
    env: Env,
) -> None:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        if fingerprint == SECOND:
            return declined_turn(messages)
        return says_verified(messages, fingerprint)

    scripted(env, record_verifier=answer)

    run = start_verifiers(env, *recorded(), verify_records())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == "verify_records: 2 verifiers ran: 1 verified, 1 declined"
    assert (
        summary_lines(reply)[SECOND][3] == f"declined by the API: the sub-agent failed: {MESSAGE}"
    )
    assert reply.splitlines().count(VERIFIER_TAIL) == 1
    assert "To run a fresh verifier for these" not in reply


DECLINED_PREFIX = "the model declined the request (category cyber): "
DECLINED_WORDS = "the API declined the call of this hunter"


class SilentDeclineError(ModelDeclinedError):
    def __str__(self) -> str:
        return ""


def declined_with(explanation: str) -> Callable[[Sequence[BaseMessage]], AIMessage]:
    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        if agent_of(messages) == "hunter-2":
            reply = AIMessage(
                content="",
                usage_metadata={"input_tokens": 100, "output_tokens": 4, "total_tokens": 104},
            )
            raise ModelDeclinedError(reply, "cyber", explanation)
        return covers(messages)

    return answer


def deferred_reason(env: Env, run: Run) -> str:
    units = [unit for unit in ledger_of_run(env, run).values() if unit["status"] == "deferred"]
    assert len(units) == 1, "the unit of the declined hunter is deferred"
    [unit] = units
    assert unit["agent_id"] is None
    [reason] = unit["unresolved"]
    assert isinstance(reason, str)
    return reason


def one_unit(messages: Sequence[BaseMessage]) -> AIMessage:
    return calls(("add_units", {"units": [new_unit_arguments(ALL_REFS[0])]}))


def declines_every_hunter(messages: Sequence[BaseMessage]) -> AIMessage:
    return declined_turn(messages)


def says_complete() -> Callable[[Sequence[BaseMessage]], AIMessage]:
    return writes("architecture.md", "REPORT.md", metadata=AGENT_COMPLETE)


def defers_the_first_unit_itself(messages: Sequence[BaseMessage]) -> AIMessage:
    fields = {"status": "deferred", "unresolved": ["Left for a later pass by the main agent."]}
    return calls(("update_unit", {"unit": "u1", "fields": fields}))


@pytest.mark.parametrize(
    "explanation",
    [
        "The request was declined. ",
        "The request was declined.\t",
        "The  request   was\u00a0declined.\u3000",
        "x" * (MAX_ERROR_CHARACTERS - len(DECLINED_PREFIX) - 1) + " tail",
        "x" * (MAX_ERROR_CHARACTERS - len(DECLINED_PREFIX) - 2) + "  tail",
    ],
    ids=["ends_in_space", "ends_in_tab", "other_blanks", "cut_on_space", "cut_on_the_second_space"],
)
@needs_node
def test_the_reason_of_a_declined_hunter_has_no_blank_at_either_end_and_the_unit_is_deferred(
    env: Env, explanation: str
) -> None:
    env.script.sub = declined_with(explanation)
    env.script.main = [seeded_three, hunt(), stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reason = deferred_reason(env, run)
    assert reason.startswith(f"{DECLINED_WORDS}: ")
    assert reason == " ".join(reason.split()), "no blank at either end, one space between words"
    reply = tool_reply(env, 2)
    assert (
        f"error: {reason}; u2 deferred, since a new hunter would be sent the same task"
    ) in part_of(reply, "u2 | hunter-2")
    assert reply.splitlines().count(HUNTER_TAIL) == 1
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred"]


@needs_node
def test_a_declined_hunter_with_no_words_of_its_own_gives_a_reason_that_is_saved(
    env: Env,
) -> None:
    def silent(messages: Sequence[BaseMessage]) -> AIMessage:
        if agent_of(messages) != "hunter-2":
            return covers(messages)
        raise SilentDeclineError(AIMessage(content=""))

    env.script.sub = silent
    env.script.main = [seeded_three, hunt(), stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert deferred_reason(env, run) == DECLINED_WORDS
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred"]


@needs_node
def test_an_audit_whose_only_hunter_was_declined_ends_incomplete_whatever_the_agent_wrote(
    env: Env,
) -> None:
    env.script.sub = declines_every_hunter
    env.script.main = [one_unit, hunt(), says_complete()]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert statuses(env, run) == ["deferred"]
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    result = AuditOutput.from_json(saved)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", "hunter_declined")
    assert metadata_of(env, run) == {
        "run_status": "incomplete",
        "incomplete_reason": "hunter_declined",
        "agent_note": "written by the agent",
    }
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    check = check_audit_output(output, SCRIPTS)
    assert check.problems == []
    assert (check.run_status, check.incomplete_reason) == ("incomplete", "hunter_declined")
    passes_the_validators(env, run)


@needs_node
def test_an_audit_with_one_unit_deferred_for_a_decline_and_two_covered_ends_incomplete(
    env: Env,
) -> None:
    env.script.sub = declines("hunter-2")
    env.script.main = [seeded_three, hunt(), says_complete()]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred"]
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    result = AuditOutput.from_json(saved)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", "hunter_declined")
    metadata = metadata_of(env, run)
    assert (metadata["run_status"], metadata["incomplete_reason"]) == (
        "incomplete",
        "hunter_declined",
    )


@needs_node
def test_an_audit_with_a_unit_that_the_main_agent_deferred_itself_stays_complete(
    env: Env,
) -> None:
    env.script.sub = covers
    env.script.main = [seeded_three, defers_the_first_unit_itself, hunt(), says_complete()]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred"]
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    result = AuditOutput.from_json(saved)
    assert (result.run_status, result.incomplete_reason) == ("complete", None)
    assert metadata_of(env, run) == json.loads(AGENT_COMPLETE)


def updates_the_declined_unit(**fields: object) -> Callable[[Sequence[BaseMessage]], AIMessage]:
    return lambda messages: calls(("update_unit", {"unit": "u2", "fields": fields}))


def audit_result(env: Env, run: Run) -> AuditOutput:
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    return AuditOutput.from_json(saved)


def assert_incomplete_for_a_decline(env: Env, run: Run) -> None:
    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", "hunter_declined")
    metadata = metadata_of(env, run)
    assert (metadata["run_status"], metadata["incomplete_reason"]) == (
        "incomplete",
        "hunter_declined",
    )


@needs_node
def test_a_line_the_main_agent_puts_before_the_decline_does_not_make_the_audit_complete(
    env: Env,
) -> None:
    env.script.sub = declines("hunter-2")
    env.script.main = [
        seeded_three,
        hunt(),
        updates_the_declined_unit(
            unresolved=["Context from the main agent.", f"{DECLINED_WORDS}: {MESSAGE}"]
        ),
        says_complete(),
    ]

    run = start(env)

    assert_incomplete_for_a_decline(env, run)
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred"]


@needs_node
def test_a_reason_the_main_agent_writes_over_the_decline_does_not_make_the_audit_complete(
    env: Env,
) -> None:
    env.script.sub = declines("hunter-2")
    env.script.main = [
        seeded_three,
        hunt(),
        updates_the_declined_unit(unresolved=["Left for a later pass by the main agent."]),
        says_complete(),
    ]

    run = start(env)

    assert_incomplete_for_a_decline(env, run)
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred"]


@needs_node
def test_a_unit_the_main_agent_defers_with_the_words_of_a_decline_stays_complete(
    env: Env,
) -> None:
    def defers_in_the_words_of_a_decline(messages: Sequence[BaseMessage]) -> AIMessage:
        fields = {"status": "deferred", "unresolved": [f"{DECLINED_WORDS}: written by the agent"]}
        return calls(("update_unit", {"unit": "u1", "fields": fields}))

    env.script.sub = covers
    env.script.main = [seeded_three, defers_in_the_words_of_a_decline, hunt(), says_complete()]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("complete", None)
    assert metadata_of(env, run) == json.loads(AGENT_COMPLETE)
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred"]


@needs_node
def test_a_declined_unit_the_main_agent_plans_again_and_has_hunted_stays_complete(
    env: Env,
) -> None:
    env.script.sub = declines("hunter-2")
    env.script.main = [
        seeded_three,
        hunt(),
        updates_the_declined_unit(status="planned", unresolved=[]),
        hunt(),
        says_complete(),
    ]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert sorted(statuses(env, run)) == ["covered", "covered", "covered"]
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("complete", None)
    assert metadata_of(env, run) == json.loads(AGENT_COMPLETE)


@needs_node
def test_a_declined_unit_the_main_agent_renames_still_ends_the_audit_incomplete(
    env: Env,
) -> None:
    env.script.sub = declines("hunter-2")
    env.script.main = [
        seeded_three,
        hunt(),
        updates_the_declined_unit(canonical_refs=BILLING_REFS),
        says_complete(),
    ]

    run = start(env)

    assert_incomplete_for_a_decline(env, run)
    ledger = ledger_of_run(env, run)
    assert SCRIPTS.coverage_id(BILLING_REFS) in ledger, "the unit has its new coverage_id"
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred"]


@needs_node
def test_a_lone_surrogate_in_the_explanation_does_not_stop_the_unit_from_being_deferred(
    env: Env,
) -> None:
    env.script.sub = declined_with("\ud800")
    env.script.main = [seeded_three, hunt(), says_complete()]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = tool_reply(env, 2)
    assert reply.splitlines()[0].startswith("hunt_units:"), reply
    assert reply.splitlines().count(HUNTER_TAIL) == 1
    assert "u2 deferred, since a new hunter would be sent the same task" in part_of(
        reply, "u2 | hunter-2"
    )
    assert deferred_reason(env, run).startswith(f"{DECLINED_WORDS}: ")
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred"]


REFUSED_TEXT = "text the validator refuses"


class RefusesTheTextOfTheProvider(NodeSkillScripts):
    def validate_coverage_ledger(self, path: Path) -> ScriptRun:
        if REFUSED_TEXT in path.read_text(encoding="utf-8"):
            return ScriptRun(exit_code=1, output="$[0].unresolved[0]: refused")
        return super().validate_coverage_ledger(path)


@needs_node
def test_a_ledger_that_refuses_the_full_reason_gets_the_fixed_words_alone(env: Env) -> None:
    env.script.sub = declined_with(REFUSED_TEXT)
    env.script.main = [seeded_three, hunt(), says_complete()]

    run = env.engine(scripts=RefusesTheTextOfTheProvider).start(env.project, flow(env))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert deferred_reason(env, run) == DECLINED_WORDS
    part = part_of(tool_reply(env, 2), "u2 | hunter-2")
    assert part.splitlines()[1] == (
        f"error: {DECLINED_WORDS}; u2 deferred, since a new hunter would be sent the same task"
    )
    assert REFUSED_TEXT not in part
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred"]


@needs_node
def test_the_hunting_time_is_the_reason_of_an_audit_that_also_has_a_declined_unit(
    env: Env, clock: Clock
) -> None:
    def defers_a_new_unit_after_the_time(messages: Sequence[BaseMessage]) -> AIMessage:
        clock.pass_minutes(11)
        return calls(("add_units", {"units": [new_unit_arguments(BILLING_REFS)]}))

    env.script.sub = declines("hunter-2")
    env.script.main = [seeded_three, hunt(), defers_a_new_unit_after_the_time, says_complete()]

    run = start(env, minutes=10)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert sorted(statuses(env, run)) == ["covered", "covered", "deferred", "deferred"]
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", "hunting_time_over")
    assert result.hunting is not None
    assert result.hunting.deferred_units == 1
    metadata = metadata_of(env, run)
    assert (metadata["run_status"], metadata["incomplete_reason"]) == (
        "incomplete",
        "hunting_time_over",
    )
