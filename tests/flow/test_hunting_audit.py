import functools
import json
from collections.abc import Sequence
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage
from test_hunting_time import Clock
from test_running_audit_nodes import (
    SCRIPTS,
    SKILL,
    UNIT_IDS,
    Env,
    Turn,
    audit_result,
    calls,
    critic_reply,
    failing_first,
    hunter_sub,
    hunting,
    ledger_of_run,
    muninn_messages,
    seeded_three,
    spawn,
    stop,
    stops_open,
    tool_outputs,
    tool_reply,
)
from test_running_audit_nodes import env as running_env  # noqa: F401
from typer.testing import CliRunner

from audit_fixtures import ALL_REFS, needs_node, new_unit_arguments
from muninn.cli.app import app
from muninn.core.flow import Flow
from muninn.core.models import Run, RunStatus, SubagentStatus
from muninn.core.results import AuditOutput, CoverageCritic
from muninn.flow.audit import BOOKKEEPING_NOTICE, MAIN_INSTRUCTIONS, run_audit
from muninn.flow.audit_check import MAX_READ_BYTES, check_audit_output
from muninn.flow.failed_calls import ModelDeclinedError
from muninn.flow.hunting import HUNTING_TIME_OVER, hunting_notice

runner_cli = CliRunner()
INCOMPLETE = json.dumps({"run_status": "incomplete", "incomplete_reason": "a time limit"})
AGENT_COMPLETE = json.dumps({"run_status": "complete", "agent_note": "written by the agent"})
OWN_INCOMPLETE = json.dumps(
    {"run_status": "incomplete", "incomplete_reason": "no_sandbox_to_run_the_target"}
)
ARCHITECTURE = "# Architecture\n"
REPORT = "# Report\n\nThe time limit ended the pass.\n"
OVERVIEW: tuple[str, dict[str, Any]] = ("ledger_overview", {})


@pytest.fixture
def env(running_env: Env) -> Env:  # noqa: F811
    return running_env


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    moving = Clock()
    monkeypatch.setattr("muninn.flow.runner.run_audit", functools.partial(run_audit, clock=moving))
    return moving


def limited_flow(
    env: Env, minutes: float = 10, critic_rounds: int = 0, max_subagents: int = 4
) -> Flow:
    flow = env.flow(max_subagents, critic_rounds=critic_rounds, bookkeeping="muninn")
    data = flow.model_dump()
    data["nodes"][0]["hunting_minutes"] = minutes
    return Flow.model_validate(data)


def start(env: Env, minutes: float = 10, critic_rounds: int = 0) -> Run:
    return env.engine().start(env.project, limited_flow(env, minutes, critic_rounds))


def after_the_limit(clock: Clock, turn: Turn) -> Turn:
    def late(messages: Sequence[BaseMessage]) -> AIMessage:
        clock.pass_minutes(11)
        return turn(messages)

    return late


def writes(*files: str, metadata: str = INCOMPLETE) -> Turn:
    texts = {"architecture.md": ARCHITECTURE, "REPORT.md": REPORT}
    pairs = [("write_file", {"path": f"/output/{name}", "content": texts[name]}) for name in files]
    pairs.append(("write_file", {"path": "/output/run-metadata.json", "content": metadata}))
    return lambda messages: calls(*pairs)


def not_hunted(messages: Sequence[BaseMessage]) -> AIMessage:
    units = [
        new_unit_arguments(refs, status="out_of_scope", unresolved=["Outside the source boundary."])
        for refs in ALL_REFS
    ]
    return calls(("add_units", {"units": units}))


def result_of(env: Env, run: Run) -> AuditOutput:
    return audit_result(env, run)


def passes_the_validators(env: Env, run: Run) -> None:
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    ledger = SCRIPTS.validate_coverage_ledger(output / "coverage-ledger.json")
    assert ledger.passed, ledger.output
    findings = SCRIPTS.validate_findings(output / "findings.json")
    assert findings.passed, findings.output


def reasons(env: Env, run: Run) -> list[tuple[str, object, object]]:
    units = ledger_of_run(env, run).values()
    return [(unit["status"], unit["agent_id"], unit["unresolved"]) for unit in units]


@needs_node
def test_before_the_limit_the_hunter_summary_and_the_overview_end_with_the_time_left(
    env: Env, clock: Clock
) -> None:
    env.script.sub = hunter_sub
    env.script.main = [
        seeded_three,
        hunting("hunter-1", "0,1", ["u1", "u2"]),
        lambda messages: calls(OVERVIEW),
        stops_open,
    ]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    line = "hunting time left: 10.0 minutes of 10"
    assert tool_reply(env, 2).splitlines()[-1] == line
    assert "u1 covered" in tool_reply(env, 2)
    assert tool_reply(env, 3).splitlines()[-1] == line
    assert ledger_of_run(env, run)[UNIT_IDS[2]]["status"] == "planned"


@needs_node
def test_after_the_limit_a_spawn_with_units_starts_no_sub_agent_and_says_what_to_do(
    env: Env, clock: Clock
) -> None:
    env.script.sub = hunter_sub
    env.script.main = [
        seeded_three,
        after_the_limit(clock, hunting("hunter-1", "0,1", ["u1", "u2"])),
        stops_open,
    ]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    refused = tool_reply(env, 2)
    assert refused.startswith("error: no sub-agent started:")
    assert "hunting time" in refused
    assert "deferred 3 units" in refused
    assert "no other hunter and no other coverage critic" in refused
    assert "Phase 3" in refused
    assert "REPORT.md" in refused
    assert env.requests("research") == []
    assert env.store.list_subagents(run.id, "audit") == []
    assert reasons(env, run) == [("deferred", None, [HUNTING_TIME_OVER])] * 3
    passes_the_validators(env, run)


@needs_node
def test_a_hunter_that_waits_for_a_slot_past_the_limit_does_not_start(
    env: Env, clock: Clock
) -> None:
    def slow(messages: Sequence[BaseMessage]) -> AIMessage:
        clock.pass_minutes(11)
        return hunter_sub(messages)

    env.script.sub = slow
    env.script.main = [
        seeded_three,
        lambda messages: calls(
            spawn("HUNT hunter-1 0", agent_id="hunter-1", units=["u1"]),
            spawn("HUNT hunter-2 1", agent_id="hunter-2", units=["u2"]),
        ),
        stops_open,
    ]

    run = env.engine().start(env.project, limited_flow(env, max_subagents=1))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    replies = [reply.text for reply in tool_outputs(env.requests("main")[2].messages)]
    [refusal] = [reply for reply in replies if reply.startswith("error: no sub-agent started:")]
    assert "hunting time" in refusal
    assert "no other hunter and no other coverage critic" in refusal
    assert len(env.requests("research")) == 1
    records = env.store.list_subagents(run.id, "audit")
    assert sorted(record.status.value for record in records) == ["done", "failed"]
    [failed] = [record for record in records if record.status is SubagentStatus.FAILED]
    assert failed.error is not None
    assert "hunting time ended while it waited for a slot" in failed.error
    assert (failed.model_calls, failed.cost_usd) == (0, 0.0)
    assert result_of(env, run).subagents == 2
    assert sorted(status for status, _, _ in reasons(env, run)) == [
        "covered",
        "deferred",
        "deferred",
    ]
    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    assert saved["hunting"]["refused_hunters"] == 1
    passes_the_validators(env, run)


@needs_node
def test_a_refused_spawn_does_not_use_up_the_agent_id(env: Env, clock: Clock) -> None:
    env.script.sub = hunter_sub
    env.script.main = [
        seeded_three,
        after_the_limit(clock, hunting("hunter-1", "0", ["u1"])),
        hunting("hunter-1", "0", None),
        stops_open,
    ]

    run = start(env)

    assert tool_reply(env, 2).startswith("error: no sub-agent started:")
    assert not tool_reply(env, 3).startswith("error")
    assert [r.agent_id for r in env.store.list_subagents(run.id, "audit")] == ["hunter-1"]


@needs_node
def test_a_sub_agent_without_units_that_starts_after_the_limit_cannot_be_applied_as_a_hunter(
    env: Env, clock: Clock
) -> None:
    env.script.sub = hunter_sub
    env.script.main = [
        seeded_three,
        after_the_limit(clock, hunting("hunter-1", "0,1", None)),
        lambda messages: calls(("apply_reply", {"agent_id": "hunter-1"})),
        stops_open,
    ]

    run = start(env)

    assert tool_reply(env, 3).startswith("error:")
    assert "hunting time" in tool_reply(env, 3)
    assert {status for status, _, _ in reasons(env, run)} == {"deferred"}


@needs_node
def test_a_hunter_that_ends_after_the_limit_has_its_reply_applied_and_the_rest_is_deferred(
    env: Env, clock: Clock
) -> None:
    def slow(messages: Sequence[BaseMessage]) -> AIMessage:
        clock.pass_minutes(11)
        return hunter_sub(messages)

    env.script.sub = slow
    env.script.main = [seeded_three, hunting("hunter-1", "0,1", ["u1", "u2"]), stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    ledger = ledger_of_run(env, run)
    assert [ledger[unit]["status"] for unit in UNIT_IDS] == ["covered", "covered", "deferred"]
    summary = tool_reply(env, 2)
    assert "u1 covered" in summary
    assert summary.splitlines()[-1].startswith("the hunting time of 10 minutes is over")
    assert "deferred 1 unit " in summary.splitlines()[-1]
    passes_the_validators(env, run)


@needs_node
def test_the_units_of_a_hunter_that_fails_after_the_limit_are_deferred_not_planned(
    env: Env, clock: Clock
) -> None:
    def failing(messages: Sequence[BaseMessage]) -> AIMessage:
        clock.pass_minutes(11)
        return failing_first(6, hunter_sub)(messages)

    env.script.sub = failing
    env.script.main = [seeded_three, hunting("hunter-1", "0,1", ["u1", "u2"]), stops_open]

    run = start(env)

    failure = tool_reply(env, 2)
    assert failure.startswith("error: the sub-agent failed")
    assert failure.splitlines()[-1].startswith("the hunting time of 10 minutes is over")
    assert "deferred 3 units" in failure.splitlines()[-1]
    assert reasons(env, run) == [("deferred", None, [HUNTING_TIME_OVER])] * 3
    passes_the_validators(env, run)


@needs_node
def test_an_audit_with_no_gate_that_stops_after_the_limit_with_a_planned_unit_is_not_sent_back(
    env: Env, clock: Clock
) -> None:
    env.script.main = [seeded_three, after_the_limit(clock, writes("architecture.md", "REPORT.md"))]

    run = start(env, critic_rounds=0)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(env.requests("main")) == 3
    assert muninn_messages(env, run)[1:] == []
    assert reasons(env, run) == [("deferred", None, [HUNTING_TIME_OVER])] * 3
    result = result_of(env, run)
    assert result.run_status == "incomplete"
    assert result.coverage_critic is None
    assert env.script.critic_calls == 0
    passes_the_validators(env, run)


@needs_node
def test_a_report_written_before_muninn_deferred_the_units_at_a_stop_is_sent_back_once(
    env: Env, clock: Clock
) -> None:
    env.script.main = [
        seeded_three,
        after_the_limit(clock, writes("architecture.md", "REPORT.md")),
        stop,
        writes("REPORT.md"),
    ]

    run = start(env, critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, work] = muninn_messages(env, run)
    assert "/output/REPORT.md was written before the records" in work
    assert "planned" not in work
    assert reasons(env, run) == [("deferred", None, [HUNTING_TIME_OVER])] * 3
    result = result_of(env, run)
    assert result.run_status == "incomplete"
    assert result.coverage_critic is None
    assert result.open_work is not None
    assert result.open_work.rounds == 1
    assert result.open_work.stale_report is False
    assert env.script.critic_calls == 0
    passes_the_validators(env, run)


@needs_node
def test_a_limit_that_passes_while_the_validators_run_is_seen_before_work_is_sent_back(
    env: Env, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked = check_audit_output
    runs: list[int] = []

    def slow_check(*args: Any, **kwargs: Any) -> Any:
        runs.append(1)
        if len(runs) == 1:
            clock.pass_minutes(11)
        return checked(*args, **kwargs)

    monkeypatch.setattr("muninn.flow.audit.check_audit_output", slow_check)
    env.script.main = [
        seeded_three,
        writes("architecture.md", "REPORT.md"),
        stop,
        writes("REPORT.md"),
    ]

    run = start(env, critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, work] = muninn_messages(env, run)
    assert "/output/REPORT.md was written before the records" in work
    assert "planned" not in work
    assert "unfinished" not in work
    assert reasons(env, run) == [("deferred", None, [HUNTING_TIME_OVER])] * 3
    assert env.script.critic_calls == 0


@needs_node
@pytest.mark.parametrize("critic_rounds", [0, 2])
def test_a_unit_that_is_in_progress_when_the_agent_stops_after_the_limit_is_deferred_too(
    env: Env, clock: Clock, critic_rounds: int
) -> None:
    hold = calls(
        (
            "update_unit",
            {"unit": "u1", "fields": {"status": "in_progress", "agent_id": "hunter-1"}},
        )
    )
    env.script.main = [
        seeded_three,
        lambda messages: hold,
        after_the_limit(clock, writes("architecture.md", "REPORT.md")),
        stop,
        writes("REPORT.md"),
    ]

    run = start(env, critic_rounds=critic_rounds)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(muninn_messages(env, run)) == 1 + (critic_rounds > 0)
    assert env.script.critic_calls == 0
    assert reasons(env, run) == [("deferred", None, [HUNTING_TIME_OVER])] * 3
    passes_the_validators(env, run)


@needs_node
def test_after_the_limit_the_gate_runs_no_critic_but_still_sends_back_the_other_open_work(
    env: Env, clock: Clock
) -> None:
    env.script.main = [
        seeded_three,
        after_the_limit(clock, writes("architecture.md")),
        stop,
        writes("REPORT.md"),
    ]

    run = start(env, critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, work] = muninn_messages(env, run)
    assert "/output/REPORT.md is missing." in work
    assert "planned" not in work
    assert env.script.critic_calls == 0
    result = result_of(env, run)
    assert result.coverage_critic is None
    assert result.open_work is not None
    assert result.open_work.rounds == 1
    assert result.run_status == "incomplete"


@needs_node
def test_before_the_limit_the_gate_runs_the_critic_as_before(env: Env, clock: Clock) -> None:
    env.script.main = [not_hunted, writes("architecture.md", "REPORT.md")]
    env.script.critic = ['{"missing_units": [], "reassign_ids": [], "stop": true}']

    run = start(env, critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert env.script.critic_calls == 1


class LateCritic(list[str | Exception]):
    """Critic replies that pass the limit while each of them is being given."""

    def __init__(self, clock: Clock, *replies: str | Exception) -> None:
        super().__init__(replies)
        self.clock = clock

    def __getitem__(self, index: Any) -> Any:
        self.clock.pass_minutes(11)
        return super().__getitem__(index)


@needs_node
def test_a_critic_that_returns_after_the_limit_sends_nothing_back(env: Env, clock: Clock) -> None:
    env.script.main = [not_hunted, writes("architecture.md", "REPORT.md")]
    env.script.critic = LateCritic(clock, critic_reply(missing=1))

    run = start(env, critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(muninn_messages(env, run)) == 1
    assert env.script.critic_calls == 1
    result = result_of(env, run)
    assert result.run_status == "incomplete"
    assert result.coverage_critic == CoverageCritic(corrections=0, missing_units=1, reassign_ids=0)


CRITIC_NOT_CLEAN = "coverage_critic_not_clean"


def late_critic_run(env: Env, clock: Clock, reply: str, metadata: str, first: Turn) -> Run:
    env.script.main = [first, writes("architecture.md", "REPORT.md", metadata=metadata)]
    env.script.critic = LateCritic(clock, reply)
    return start(env, critic_rounds=2)


def assert_ended_by_the_critic(env: Env, run: Run) -> None:
    result = result_of(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", CRITIC_NOT_CLEAN)
    assert metadata_of(env, run) == {
        "run_status": "incomplete",
        "incomplete_reason": CRITIC_NOT_CLEAN,
        "agent_note": "written by the agent",
    }
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    check = check_audit_output(output, SCRIPTS)
    assert check.problems == []
    assert (check.run_status, check.incomplete_reason) == ("incomplete", CRITIC_NOT_CLEAN)


@needs_node
@pytest.mark.parametrize(
    "reply",
    [critic_reply(missing=2), critic_reply(reassign=1)],
    ids=["missing_units", "units_to_reassign"],
)
def test_a_complete_audit_whose_critic_names_gaps_after_the_limit_ends_as_incomplete(
    env: Env, clock: Clock, reply: str
) -> None:
    run = late_critic_run(env, clock, reply, AGENT_COMPLETE, not_hunted)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(muninn_messages(env, run)) == 1, "nothing goes back after the critic's reply"
    assert env.script.critic_calls == 1
    result = result_of(env, run)
    assert result.hunting is not None
    assert result.hunting.reached
    assert result.coverage_critic is not None
    assert result.coverage_critic.corrections == 0
    assert_ended_by_the_critic(env, run)


@needs_node
def test_a_complete_audit_whose_critic_is_clean_after_the_limit_stays_complete(
    env: Env, clock: Clock
) -> None:
    run = late_critic_run(env, clock, critic_reply(), AGENT_COMPLETE, not_hunted)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(muninn_messages(env, run)) == 1
    result = result_of(env, run)
    assert (result.run_status, result.incomplete_reason) == ("complete", None)
    assert result.coverage_critic == CoverageCritic(corrections=0, missing_units=0, reassign_ids=0)
    assert metadata_of(env, run) == json.loads(AGENT_COMPLETE)


@needs_node
def test_a_complete_audit_whose_critic_gaps_were_passed_on_before_the_limit_stays_complete(
    env: Env, clock: Clock
) -> None:
    reply = critic_reply(missing=1)
    complete = writes("architecture.md", "REPORT.md", metadata=AGENT_COMPLETE)
    env.script.main = [
        not_hunted,
        complete,
        stop,
        after_the_limit(clock, complete),
        stop,
    ]
    env.script.critic = [reply]

    run = start(env, critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_task, correction] = muninn_messages(env, run)
    assert reply in correction
    assert env.script.critic_calls == 1, "no critic is asked after the limit"
    result = result_of(env, run)
    assert result.hunting is not None
    assert result.hunting.reached
    assert result.coverage_critic == CoverageCritic(corrections=1, missing_units=1, reassign_ids=0)
    assert (result.run_status, result.incomplete_reason) == ("complete", None)
    assert metadata_of(env, run) == json.loads(AGENT_COMPLETE)


@needs_node
def test_an_audit_that_the_agent_ended_as_incomplete_keeps_its_reason_when_the_critic_names_gaps(
    env: Env, clock: Clock
) -> None:
    run = late_critic_run(env, clock, critic_reply(missing=1), OWN_INCOMPLETE, not_hunted)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    result = result_of(env, run)
    assert (result.run_status, result.incomplete_reason) == (
        "incomplete",
        "no_sandbox_to_run_the_target",
    )
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert (output / "run-metadata.json").read_text(encoding="utf-8") == OWN_INCOMPLETE


@needs_node
def test_the_reason_of_the_limit_comes_before_the_critic_s_when_both_apply(
    env: Env, clock: Clock
) -> None:
    deferred = new_unit_arguments(
        ALL_REFS[0], status="deferred", unresolved=[f"{HUNTING_TIME_OVER}: deferred by the agent"]
    )
    others = [
        new_unit_arguments(refs, status="out_of_scope", unresolved=["Outside the source boundary."])
        for refs in ALL_REFS[1:]
    ]
    first = lambda messages: calls(("add_units", {"units": [deferred, *others]}))  # noqa: E731
    run = late_critic_run(env, clock, critic_reply(missing=1), AGENT_COMPLETE, first)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    result = result_of(env, run)
    assert result.hunting is not None
    assert result.hunting.deferred_units == 1
    assert result.coverage_critic == CoverageCritic(corrections=0, missing_units=1, reassign_ids=0)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", HUNTING_TIME_OVER)
    assert metadata_of(env, run)["incomplete_reason"] == HUNTING_TIME_OVER


@needs_node
def test_a_critic_that_gives_an_unreadable_reply_after_the_limit_is_not_asked_again(
    env: Env, clock: Clock
) -> None:
    env.script.main = [not_hunted, writes("architecture.md", "REPORT.md")]
    env.script.critic = LateCritic(clock, "no json at all", "no json at all")

    run = start(env, critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert env.script.critic_calls == 1
    assert len(muninn_messages(env, run)) == 1
    result = result_of(env, run)
    assert result.run_status == "incomplete"
    assert result.coverage_critic is None


@needs_node
def test_a_critic_whose_call_is_declined_after_the_limit_does_not_fail_the_audit(
    env: Env, clock: Clock
) -> None:
    declined = ModelDeclinedError(
        AIMessage(
            content="",
            usage_metadata={"input_tokens": 100, "output_tokens": 4, "total_tokens": 104},
        ),
        "cyber",
        "The request was declined.",
    )
    env.script.main = [not_hunted, writes("architecture.md", "REPORT.md")]
    env.script.critic = LateCritic(clock, declined, "not reached")

    run = start(env, critic_rounds=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert env.script.critic_calls == 1, "a declined critic is not started again"
    result = result_of(env, run)
    assert result.run_status == "incomplete"
    assert result.coverage_critic is None
    critic = env.store.list_subagents(run.id, "audit")[-1]
    assert critic.status is SubagentStatus.FAILED
    assert critic.error is not None
    assert critic.error.startswith("the model declined the request")


@needs_node
def test_the_result_holds_the_limit_whether_it_was_reached_and_what_it_stopped(
    env: Env, clock: Clock
) -> None:
    env.script.sub = hunter_sub
    env.script.main = [
        seeded_three,
        after_the_limit(clock, hunting("hunter-1", "0", ["u1"])),
        hunting("hunter-2", "1", ["u2"]),
        stops_open,
    ]

    run = start(env)

    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    assert saved["hunting"] == {
        "minutes": 10,
        "reached": True,
        "deferred_units": 3,
        "refused_hunters": 2,
    }


@needs_node
def test_the_result_counts_a_unit_that_the_main_agent_deferred_for_the_limit_itself(
    env: Env, clock: Clock
) -> None:
    first_two = [new_unit_arguments(refs) for refs in ALL_REFS[:2]]
    late = new_unit_arguments(
        ALL_REFS[2],
        status="deferred",
        unresolved=[f"{HUNTING_TIME_OVER}: a critic named it after the limit"],
    )
    env.script.sub = hunter_sub
    env.script.main = [
        lambda messages: calls(("add_units", {"units": first_two})),
        hunting("hunter-1", "0,1", ["u1", "u2"]),
        after_the_limit(clock, lambda messages: calls(("add_units", {"units": [late]}))),
        stops_open,
    ]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert [unit["status"] for unit in ledger_of_run(env, run).values()].count("deferred") == 1
    limit = result_of(env, run).hunting
    assert limit is not None
    assert limit.deferred_units == 1


@needs_node
def test_the_result_of_a_limit_that_was_not_reached_says_so(env: Env, clock: Clock) -> None:
    env.script.main = [seeded_three, stops_open]

    run = start(env)

    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    assert saved["hunting"] == {
        "minutes": 10,
        "reached": False,
        "deferred_units": 0,
        "refused_hunters": 0,
    }


@needs_node
def test_run_show_prints_one_line_for_the_limit(env: Env, clock: Clock) -> None:
    env.script.main = [
        seeded_three,
        after_the_limit(clock, hunting("hunter-1", "0", ["u1"])),
        stops_open,
    ]
    run = start(env)

    shown = runner_cli.invoke(app, ["run", "show", run.id])

    assert shown.exit_code == 0, shown.output
    lines = [line for line in shown.output.splitlines() if line.startswith("Hunting time")]
    assert lines == [
        "Hunting time of audit node audit: limit 10 minutes, reached, "
        "3 units deferred, 1 hunter refused"
    ]


@needs_node
def test_run_show_says_a_limit_that_was_not_reached(env: Env, clock: Clock) -> None:
    env.script.main = [seeded_three, stops_open]
    run = start(env, minutes=1.5)

    shown = runner_cli.invoke(app, ["run", "show", run.id])

    assert (
        "Hunting time of audit node audit: limit 1.5 minutes, not reached, "
        "0 units deferred, 0 hunters refused"
    ) in shown.output


@needs_node
def test_a_node_without_a_limit_has_no_hunting_in_its_result_and_no_line_in_run_show(
    env: Env,
) -> None:
    env.script.main = [seeded_three, stops_open]

    run = env.start(bookkeeping="muninn")

    saved = env.store.read_node_result(run.id, "audit")
    assert saved is not None
    assert "hunting" not in saved
    shown = runner_cli.invoke(app, ["run", "show", run.id])
    assert "Hunting time" not in shown.output


@needs_node
def test_with_a_limit_the_instructions_of_the_main_agent_say_what_muninn_does_at_it(
    env: Env, clock: Clock
) -> None:
    env.script.main = [stops_open]

    start(env, minutes=12)

    [first, *_] = env.requests("main")
    [system] = [m for m in first.messages if isinstance(m, SystemMessage)]
    assert system.text == (
        MAIN_INSTRUCTIONS.format(skill=SKILL, limit=4) + BOOKKEEPING_NOTICE + hunting_notice(12)
    )
    for part in ("12 minutes", HUNTING_TIME_OVER, "spawn_subagent", "reassign_unit", "apply_reply"):
        assert part in system.text


def test_the_notice_names_the_limit_in_the_words_of_the_flow() -> None:
    assert "1.5 minutes" in hunting_notice(1.5)
    assert "10 minutes" in hunting_notice(10)
    assert "10.0" not in hunting_notice(10)


@needs_node
@pytest.mark.parametrize("tool", ["verify_candidates", "verify_records"])
def test_a_verifier_tool_called_after_the_limit_defers_the_planned_units_first(
    env: Env, clock: Clock, tool: str
) -> None:
    seen: list[list[str]] = []

    def looks_and_stops(messages: Sequence[BaseMessage]) -> AIMessage:
        ledger = json.loads((env.running_output() / "coverage-ledger.json").read_text("utf-8"))
        by_id = {unit["coverage_id"]: unit for unit in ledger}
        seen.append([by_id[coverage_id]["status"] for coverage_id in UNIT_IDS])
        return stops_open(messages)

    env.script.sub = hunter_sub
    env.script.main = [
        seeded_three,
        hunting("hunter-1", "0", ["u1"]),
        after_the_limit(clock, lambda messages: calls((tool, {"prompt": "VERIFY"}))),
        looks_and_stops,
    ]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert seen == [["covered", "deferred", "deferred"]], "the units when the tool had replied"


def defers_for_the_limit(clock: Clock) -> Turn:
    return after_the_limit(clock, lambda messages: calls(OVERVIEW))


def metadata_of(env: Env, run: Run) -> dict[str, Any]:
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    metadata: dict[str, Any] = json.loads(
        (output / "run-metadata.json").read_text(encoding="utf-8")
    )
    return metadata


@needs_node
@pytest.mark.parametrize("critic_rounds", [2, 0], ids=["with_the_gate", "without_the_gate"])
def test_an_audit_with_a_unit_deferred_for_the_limit_ends_as_incomplete_whatever_the_agent_wrote(
    env: Env, clock: Clock, critic_rounds: int
) -> None:
    env.script.main = [
        seeded_three,
        defers_for_the_limit(clock),
        writes("architecture.md", "REPORT.md", metadata=AGENT_COMPLETE),
    ]

    run = start(env, critic_rounds=critic_rounds)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert reasons(env, run) == [("deferred", None, [HUNTING_TIME_OVER])] * 3
    result = result_of(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", HUNTING_TIME_OVER)
    assert metadata_of(env, run) == {
        "run_status": "incomplete",
        "incomplete_reason": HUNTING_TIME_OVER,
        "agent_note": "written by the agent",
    }
    shown = runner_cli.invoke(app, ["run", "show", run.id])
    assert shown.exit_code == 0, shown.output
    assert "Audit node audit ended incomplete: hunting_time_over" in shown.output.splitlines()
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    check = check_audit_output(output, SCRIPTS)
    assert check.problems == []
    assert (check.run_status, check.incomplete_reason) == ("incomplete", HUNTING_TIME_OVER)
    passes_the_validators(env, run)


@needs_node
def test_the_file_keeps_the_text_of_the_other_fields_when_muninn_sets_the_status(
    env: Env, clock: Clock
) -> None:
    note = "한국어로 쓴 메모"
    env.script.main = [
        seeded_three,
        defers_for_the_limit(clock),
        writes(
            "architecture.md",
            "REPORT.md",
            metadata=json.dumps({"run_status": "complete", "agent_note": note}, ensure_ascii=False),
        ),
    ]

    run = start(env, critic_rounds=0)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    text = (output / "run-metadata.json").read_text(encoding="utf-8")
    assert f'"agent_note": "{note}"' in text
    assert '"run_status": "incomplete"' in text


@needs_node
@pytest.mark.parametrize("critic_rounds", [2, 0], ids=["with_the_gate", "without_the_gate"])
def test_an_audit_that_the_agent_ended_as_incomplete_keeps_its_reason_and_its_file(
    env: Env, clock: Clock, critic_rounds: int
) -> None:
    env.script.main = [
        seeded_three,
        defers_for_the_limit(clock),
        writes("architecture.md", "REPORT.md", metadata=OWN_INCOMPLETE),
    ]

    run = start(env, critic_rounds=critic_rounds)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    result = result_of(env, run)
    assert (result.run_status, result.incomplete_reason) == (
        "incomplete",
        "no_sandbox_to_run_the_target",
    )
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert (output / "run-metadata.json").read_text(encoding="utf-8") == OWN_INCOMPLETE


@needs_node
def test_a_limit_that_deferred_no_unit_leaves_a_complete_audit_complete(
    env: Env, clock: Clock
) -> None:
    env.script.main = [
        not_hunted,
        after_the_limit(clock, writes("architecture.md", "REPORT.md", metadata=AGENT_COMPLETE)),
    ]

    run = start(env, critic_rounds=0)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    result = result_of(env, run)
    assert (result.run_status, result.incomplete_reason) == ("complete", None)
    assert result.hunting is not None
    assert (result.hunting.reached, result.hunting.deferred_units) == (True, 0)
    assert metadata_of(env, run) == json.loads(AGENT_COMPLETE)


@needs_node
def test_the_instructions_of_the_main_agent_say_that_a_unit_deferred_for_the_limit_ends_incomplete(
    env: Env, clock: Clock
) -> None:
    env.script.main = [stops_open]

    start(env, minutes=12)

    [first, *_] = env.requests("main")
    [system] = [m for m in first.messages if isinstance(m, SystemMessage)]
    assert (
        "An audit with a unit deferred for it ends as incomplete: when run-metadata.json says "
        "complete, muninn sets its run_status to incomplete and its incomplete_reason to "
        "hunting_time_over."
    ) in system.text


def compact(metadata: dict[str, Any]) -> str:
    return json.dumps(metadata, separators=(",", ":"))


@needs_node
def test_a_unit_deferred_with_the_reason_of_the_limit_before_the_time_is_over_changes_nothing(
    env: Env, clock: Clock
) -> None:
    early = new_unit_arguments(
        ALL_REFS[0], status="deferred", unresolved=[f"{HUNTING_TIME_OVER}: named too early"]
    )
    others = [
        new_unit_arguments(refs, status="out_of_scope", unresolved=["Outside the source boundary."])
        for refs in ALL_REFS[1:]
    ]
    env.script.main = [
        lambda messages: calls(("add_units", {"units": [early, *others]})),
        writes("architecture.md", "REPORT.md", metadata=AGENT_COMPLETE),
    ]

    run = start(env, critic_rounds=0)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    result = result_of(env, run)
    assert (result.run_status, result.incomplete_reason) == ("complete", None)
    assert result.hunting is not None
    assert (result.hunting.reached, result.hunting.deferred_units) == (False, 1)
    assert metadata_of(env, run) == json.loads(AGENT_COMPLETE)
    shown = runner_cli.invoke(app, ["run", "show", run.id])
    assert shown.exit_code == 0, shown.output
    assert not any("ended incomplete" in line for line in shown.output.splitlines())


@needs_node
def test_a_field_with_an_escaped_lone_surrogate_stays_as_it_was_when_muninn_sets_the_status(
    env: Env, clock: Clock
) -> None:
    metadata = (
        '{"run_status": "complete", "note": "\\ud83d", "agent_note": "한국어로 쓴 메모", '
        '"face": "\\ud83d\\ude00"}'
    )
    env.script.main = [
        seeded_three,
        defers_for_the_limit(clock),
        writes("architecture.md", "REPORT.md", metadata=metadata),
    ]

    run = start(env, critic_rounds=0)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    result = result_of(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", HUNTING_TIME_OVER)
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    text = (output / "run-metadata.json").read_text(encoding="utf-8")
    assert '"note": "\\ud83d"' in text
    assert '"agent_note": "한국어로 쓴 메모"' in text
    assert json.loads(text) == {
        "run_status": "incomplete",
        "incomplete_reason": HUNTING_TIME_OVER,
        "note": "\ud83d",
        "agent_note": "한국어로 쓴 메모",
        "face": "\U0001f600",
    }


@needs_node
def test_a_compact_file_that_the_indented_form_would_make_too_large_stays_within_the_limit(
    env: Env, clock: Clock
) -> None:
    metadata = {"run_status": "complete", "scope_paths": ["a"] * 800_000}
    agent_text = compact(metadata)
    assert len(agent_text) <= MAX_READ_BYTES < len(json.dumps(metadata, indent=2))
    env.script.main = [
        seeded_three,
        defers_for_the_limit(clock),
        writes("architecture.md", "REPORT.md", metadata=agent_text),
    ]

    run = start(env, critic_rounds=0)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    path = output / "run-metadata.json"
    assert path.stat().st_size <= MAX_READ_BYTES
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "run_status": "incomplete",
        "incomplete_reason": HUNTING_TIME_OVER,
        "scope_paths": ["a"] * 800_000,
    }
    assert check_audit_output(output, SCRIPTS).problems == []


@needs_node
def test_a_file_so_close_to_the_limit_that_the_two_fields_do_not_fit_fails_the_node(
    env: Env, clock: Clock
) -> None:
    empty = compact({"run_status": "complete", "pad": ""})
    agent_text = compact({"run_status": "complete", "pad": "x" * (MAX_READ_BYTES - len(empty))})
    assert len(agent_text.encode("utf-8")) == MAX_READ_BYTES
    env.script.main = [
        seeded_three,
        defers_for_the_limit(clock),
        writes("architecture.md", "REPORT.md", metadata=agent_text),
    ]

    run = start(env, critic_rounds=0)

    assert run.status is RunStatus.FAILED
    assert run.stop_reason is not None
    assert "run-metadata.json" in run.stop_reason
    assert str(MAX_READ_BYTES) in run.stop_reason
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert (output / "run-metadata.json").read_text(encoding="utf-8") == agent_text


def text_of_metadata(env: Env, run: Run) -> str:
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    return (output / "run-metadata.json").read_text(encoding="utf-8", newline="")


def sets_the_status_of(env: Env, clock: Clock, metadata: str) -> Run:
    env.script.main = [
        seeded_three,
        defers_for_the_limit(clock),
        writes("architecture.md", "REPORT.md", metadata=metadata),
    ]
    return start(env, critic_rounds=0)


@needs_node
def test_the_numbers_of_the_file_stay_as_the_agent_wrote_them_when_muninn_sets_the_status(
    env: Env, clock: Clock
) -> None:
    metadata = (
        '{"run_status": "complete", "version": 1.10, '
        '"ratio": 0.12345678901234567890123456789, "big": 1e400, "huge": 1E+999}'
    )

    run = sets_the_status_of(env, clock, metadata)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert text_of_metadata(env, run) == (
        '{"run_status": "incomplete", "incomplete_reason": "hunting_time_over", '
        '"version": 1.10, "ratio": 0.12345678901234567890123456789, "big": 1e400, '
        '"huge": 1E+999}'
    )


@needs_node
def test_the_text_of_the_file_changes_only_in_the_two_values_when_muninn_sets_the_status(
    env: Env, clock: Clock
) -> None:
    metadata = (
        '{\n\t"run_status"\t:\t"complete"\t,\n\t"agent_note": "a\\u00e9\\n\\"b\\" 한국어",\n'
        '\t"incomplete_reason" : null ,\n\t"nested": {\n'
        '\t\t"run_status": "complete",\n'
        '\t\t"list": [1, 2.50, {"incomplete_reason": 7}]\n\t},\n\t"last": true\n}'
    )

    run = sets_the_status_of(env, clock, metadata)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert text_of_metadata(env, run) == (
        '{\n\t"run_status"\t:\t"incomplete"\t,\n\t"agent_note": "a\\u00e9\\n\\"b\\" 한국어",\n'
        '\t"incomplete_reason" : "hunting_time_over" ,\n\t"nested": {\n'
        '\t\t"run_status": "complete",\n'
        '\t\t"list": [1, 2.50, {"incomplete_reason": 7}]\n\t},\n\t"last": true\n}'
    )


@needs_node
def test_a_file_with_no_incomplete_reason_gets_it_straight_after_the_status(
    env: Env, clock: Clock
) -> None:
    metadata = '{"agent_note":"x","run_status":"complete","other":[1,2]}'

    run = sets_the_status_of(env, clock, metadata)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    text = text_of_metadata(env, run)
    assert text == (
        '{"agent_note":"x","run_status":"incomplete", "incomplete_reason": "hunting_time_over",'
        '"other":[1,2]}'
    )
    assert json.loads(text) == {
        "agent_note": "x",
        "run_status": "incomplete",
        "incomplete_reason": HUNTING_TIME_OVER,
        "other": [1, 2],
    }
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert check_audit_output(output, SCRIPTS).problems == []


@needs_node
def test_a_file_whose_new_text_is_exactly_the_limit_is_written(env: Env, clock: Clock) -> None:
    def metadata(status: str, reason: str, pad: int) -> str:
        return f'{{"run_status":"{status}","incomplete_reason":{reason},"pad":"{"x" * pad}"}}'

    empty = metadata("incomplete", f'"{HUNTING_TIME_OVER}"', 0)
    new_text = metadata("incomplete", f'"{HUNTING_TIME_OVER}"', MAX_READ_BYTES - len(empty))
    agent_text = metadata("complete", "null", MAX_READ_BYTES - len(empty))
    assert len(new_text.encode("utf-8")) == MAX_READ_BYTES
    assert len(agent_text.encode("utf-8")) < MAX_READ_BYTES

    run = sets_the_status_of(env, clock, agent_text)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert text_of_metadata(env, run) == new_text
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert check_audit_output(output, SCRIPTS).problems == []
