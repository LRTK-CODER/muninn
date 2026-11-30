import json
import threading
import time
from collections.abc import Sequence
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from test_hunting_audit import after_the_limit, limited_flow
from test_hunting_audit import clock as clock
from test_hunting_time import Clock
from test_running_audit_nodes import (
    UNIT_IDS,
    Env,
    Turn,
    audit_result,
    calls,
    hunter_sub,
    hunting,
    ledger_of_run,
    output_writes,
    seeded_three,
    spawn,
    three_spawns,
)
from test_running_audit_nodes import env as env
from typer.testing import CliRunner

from audit_fixtures import (
    ALL_REFS,
    attempt_of,
    ledger_unit,
    needs_validation_record,
    valid_records,
)
from fakes import text
from muninn.adapters.node_scripts import NodeSkillScripts
from muninn.cli.app import app
from muninn.core.audit import NOT_RUN, ScriptRun
from muninn.core.errors import ModelCallError, SpendCapReachedError, UsageLimitError
from muninn.core.models import NodeStatus, Run, RunStatus
from muninn.core.results import AuditOutput
from muninn.core.skills import skill_path

runner_cli = CliRunner()

CALL_FAILED = "API call failed: main"
AT_WORK = '{"run_status": "in_progress", "agent_note": "kept as written", "n": 1.0}'
KEPT_AS_WRITTEN = (
    '{"run_status": "incomplete", "incomplete_reason": "model_call_failed", '
    '"agent_note": "kept as written", "n": 1.0}'
)
OWN_REASON = '{"run_status": "incomplete", "incomplete_reason": "the agent ran out of ideas"}'
COMPLETE = '{"run_status": "complete"}'


def writes_metadata(content: str = AT_WORK) -> Turn:
    return lambda messages: calls(
        ("write_file", {"path": "/output/run-metadata.json", "content": content})
    )


def raises(error: Exception) -> Turn:
    def turn(messages: Sequence[BaseMessage]) -> AIMessage:
        raise error

    return turn


def output_then(metadata: str = AT_WORK, *after: Turn) -> list[Turn]:
    return [
        three_spawns,
        lambda messages: output_writes(valid_records(), metadata, hunter=False),
        *after,
    ]


def hunted_then(*after: Turn, metadata: str = AT_WORK) -> list[Turn]:
    return [seeded_three, writes_metadata(metadata), hunting("hunter-1", "0", ["u1"]), *after]


def metadata_text(env: Env, run: Run) -> str:
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    return (output / "run-metadata.json").read_text(encoding="utf-8")


def assert_kept(env: Env, run: Run, reason: str) -> AuditOutput:
    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    node = env.node(run)
    assert (node.status, node.error) == (NodeStatus.SUCCEEDED, None)
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", reason)
    return result


def assert_failed_as_before(env: Env, run: Run, message: str) -> None:
    assert run.status is RunStatus.FAILED
    assert env.node(run).status is NodeStatus.FAILED
    assert env.node(run).error == message
    assert env.store.read_node_result(run.id, "audit") is None


def test_run_show_prints_what_stopped_an_incomplete_audit_under_its_line(env: Env) -> None:
    env.script.main = output_then(AT_WORK, raises(ModelCallError(CALL_FAILED)))
    run = env.start()
    assert_kept(env, run, "model_call_failed")

    shown = runner_cli.invoke(app, ["run", "show", run.id])

    assert shown.exit_code == 0, shown.output
    assert shown.output.splitlines()[:3] == [
        "Audit node audit ended incomplete: model_call_failed",
        f"  stopped by: {CALL_FAILED}",
        f"Run {run.id}: succeeded",
    ]


def test_run_show_writes_out_a_control_character_of_what_stopped_the_audit(env: Env) -> None:
    env.script.main = output_then(AT_WORK, raises(ModelCallError("API call failed\x1b[2J")))
    run = env.start()

    shown = runner_cli.invoke(app, ["run", "show", run.id])

    assert "\x1b" not in shown.output
    assert "  stopped by: API call failed\\x1b[2J" in shown.output.splitlines()


def test_run_show_prints_no_stopped_by_line_when_the_audit_ended_on_its_own(env: Env) -> None:
    env.script.main = [three_spawns, lambda messages: output_writes(valid_records(), hunter=False)]
    run = env.start()

    shown = runner_cli.invoke(app, ["run", "show", run.id])

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert "stopped by" not in shown.output


def test_a_failed_call_after_work_ends_the_node_as_incomplete_with_what_it_holds(env: Env) -> None:
    env.script.main = output_then(AT_WORK, raises(ModelCallError(CALL_FAILED)))

    run = env.start()

    result = assert_kept(env, run, "model_call_failed")
    assert result.stopped_by == CALL_FAILED
    assert result.records == {"confirmed": 0, "needs_validation": 2, "rejected": 1}
    assert result.ledger is not None
    assert result.ledger.passed
    assert result.subagents == 3
    assert result.files == ["coverage-ledger.json", "findings.json", "run-metadata.json"]
    assert metadata_text(env, run) == KEPT_AS_WRITTEN


def test_a_failed_call_after_a_finished_unit_keeps_the_ledger_of_muninn(env: Env) -> None:
    env.script.sub = hunter_sub
    env.script.main = hunted_then(raises(ModelCallError(CALL_FAILED)))

    run = env.start(bookkeeping="muninn")

    result = assert_kept(env, run, "model_call_failed")
    assert result.stopped_by == CALL_FAILED
    assert result.subagents == 1
    ledger = ledger_of_run(env, run)
    assert [ledger[coverage_id]["status"] for coverage_id in UNIT_IDS] == [
        "covered",
        "planned",
        "planned",
    ]
    assert metadata_text(env, run) == KEPT_AS_WRITTEN


def test_the_stopped_by_text_is_the_first_line_of_the_error_cut_at_500_characters(
    env: Env,
) -> None:
    env.script.main = output_then(AT_WORK, raises(ModelCallError("x" * 700 + "\nsecond line")))

    run = env.start()

    assert audit_result(env, run).stopped_by == "x" * 500


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (UsageLimitError("usage limit reached"), "usage_limit_reached"),
        (SpendCapReachedError("spending cap reached"), "spending_cap_reached"),
    ],
)
def test_each_error_that_stops_the_conversation_gives_its_own_reason(
    env: Env, error: Exception, reason: str
) -> None:
    env.script.main = output_then(AT_WORK, raises(error))

    run = env.start()

    result = assert_kept(env, run, reason)
    assert result.stopped_by == str(error)
    assert f'"incomplete_reason": "{reason}"' in metadata_text(env, run)


def test_the_budget_of_the_run_ends_the_audit_as_incomplete_with_what_it_holds(env: Env) -> None:
    env.script.sub = hunter_sub
    env.script.main = hunted_then(lambda messages: text("not asked"))

    run = env.start(bookkeeping="muninn", budget=0.40)

    result = assert_kept(env, run, "budget_reached")
    assert result.stopped_by is not None
    assert result.stopped_by.startswith("budget of $0.40 reached")
    assert ledger_of_run(env, run)[UNIT_IDS[0]]["status"] == "covered"


def test_a_budget_reached_inside_a_sub_agent_ends_the_audit_and_frees_the_units_it_held(
    env: Env,
) -> None:
    def hunt_or_loop(messages: Sequence[BaseMessage]) -> AIMessage:
        if messages[1].text.startswith("HUNT hunter-1"):
            return hunter_sub(messages)
        return calls(("read_file", {"path": "/target/app.py"}))

    env.script.sub = hunt_or_loop
    env.script.main = hunted_then(
        lambda messages: calls(
            spawn("HUNT hunter-2 1", agent_id="hunter-2", units=["u2"]),
            spawn("HUNT hunter-3 2", agent_id="hunter-3", units=["u3"]),
        )
    )
    before = set(threading.enumerate())

    run = env.start(bookkeeping="muninn", budget=0.75)

    result = assert_kept(env, run, "budget_reached")
    assert result.stopped_by is not None
    assert result.stopped_by.startswith("budget of $0.75 reached")
    ledger = ledger_of_run(env, run)
    assert [(ledger[i]["status"], ledger[i]["agent_id"]) for i in UNIT_IDS] == [
        ("covered", "hunter-1"),
        ("planned", None),
        ("planned", None),
    ]
    made = len(env.model.requests)
    time.sleep(0.2)
    assert len(env.model.requests) == made
    assert [thread for thread in threading.enumerate() if thread not in before] == []


def test_a_record_of_a_unit_that_was_planned_again_is_work_to_keep(env: Env) -> None:
    scripts = NodeSkillScripts(skill_path("security-audit"))
    fingerprint = "src-handler-missing-check"
    refs = ALL_REFS[0]
    unit = ledger_unit(scripts.coverage_id(refs), refs)
    earlier = {
        **attempt_of("hunter-1"),
        "status": "candidate",
        "result_fingerprints": [fingerprint],
    }
    unit.update(wave=2, attempts=[earlier])
    ledger = scripts.sorted_ledger(json.dumps([unit]))
    records = [needs_validation_record(fingerprint)]
    env.script.main = [
        three_spawns,
        lambda messages: output_writes(records, AT_WORK, ledger=ledger, hunter=False),
        raises(ModelCallError(CALL_FAILED)),
    ]

    run = env.start()

    result = assert_kept(env, run, "model_call_failed")
    assert result.records == {"confirmed": 0, "needs_validation": 1, "rejected": 0}
    assert [unit["status"] for unit in ledger_of_run(env, run).values()] == ["planned"]


def test_an_audit_with_only_planned_units_and_no_record_fails_with_the_error(env: Env) -> None:
    env.script.main = [seeded_three, writes_metadata(), raises(ModelCallError(CALL_FAILED))]

    run = env.start(bookkeeping="muninn")

    assert_failed_as_before(env, run, CALL_FAILED)
    assert metadata_text(env, run) == AT_WORK, "a node that keeps nothing leaves the file as it was"


def test_units_that_ended_without_a_hunt_and_no_record_are_nothing_to_keep(env: Env) -> None:
    scripts = NodeSkillScripts(skill_path("security-audit"))
    units = []
    for refs, status in zip(ALL_REFS, ("deferred", "not_applicable", "out_of_scope"), strict=True):
        unit = ledger_unit(scripts.coverage_id(refs), refs)
        unit.update(status=status, unresolved=["left for a later run"])
        units.append(unit)
    ledger = scripts.sorted_ledger(json.dumps(units))
    env.script.main = [
        lambda messages: output_writes([], AT_WORK, ledger=ledger, hunter=False),
        raises(ModelCallError(CALL_FAILED)),
    ]

    run = env.start()

    assert_failed_as_before(env, run, CALL_FAILED)
    assert metadata_text(env, run) == AT_WORK


def test_units_that_the_hunting_time_defers_at_the_stop_are_nothing_to_keep(
    env: Env, clock: Clock
) -> None:
    env.script.main = [
        seeded_three,
        writes_metadata(),
        after_the_limit(clock, raises(ModelCallError(CALL_FAILED))),
    ]

    run = env.engine().start(env.project, limited_flow(env))

    assert_failed_as_before(env, run, CALL_FAILED)
    assert metadata_text(env, run) == AT_WORK


def test_an_audit_with_work_and_no_run_metadata_fails_with_the_error(env: Env) -> None:
    env.script.sub = hunter_sub
    env.script.main = [
        seeded_three,
        hunting("hunter-1", "0", ["u1"]),
        raises(ModelCallError(CALL_FAILED)),
    ]

    run = env.start(bookkeeping="muninn")

    assert_failed_as_before(env, run, CALL_FAILED)
    assert ledger_of_run(env, run)[UNIT_IDS[0]]["status"] == "covered"


def test_an_output_whose_findings_the_validator_refuses_fails_with_the_error(env: Env) -> None:
    env.script.main = [
        three_spawns,
        lambda messages: output_writes([{"verdict": 7}], AT_WORK, hunter=False),
        raises(ModelCallError(CALL_FAILED)),
    ]

    run = env.start()

    assert_failed_as_before(env, run, CALL_FAILED)


def test_a_validator_that_cannot_run_after_the_stop_leaves_the_error_as_the_end(env: Env) -> None:
    class CannotStart(NodeSkillScripts):
        def validate_coverage_ledger(self, path: Any) -> ScriptRun:
            return ScriptRun(exit_code=NOT_RUN, output="Node.js could not be started: boom")

    env.script.main = output_then(AT_WORK, raises(ModelCallError(CALL_FAILED)))

    run = env.engine(scripts=CannotStart).start(env.project, env.flow())

    assert_failed_as_before(env, run, CALL_FAILED)


def test_an_audit_that_says_incomplete_keeps_its_own_reason_and_gains_stopped_by(env: Env) -> None:
    env.script.main = output_then(OWN_REASON, raises(ModelCallError(CALL_FAILED)))

    run = env.start()

    result = assert_kept(env, run, "the agent ran out of ideas")
    assert result.stopped_by == CALL_FAILED
    assert metadata_text(env, run) == OWN_REASON


def test_an_error_that_is_not_one_of_the_four_fails_the_node_whatever_the_audit_holds(
    env: Env,
) -> None:
    env.script.main = output_then(OWN_REASON, raises(RuntimeError("an unexpected error")))

    run = env.start()

    assert_failed_as_before(env, run, "an unexpected error")
    assert metadata_text(env, run) == OWN_REASON


def test_an_audit_that_says_complete_and_is_stopped_in_the_stop_gate_ends_as_incomplete(
    env: Env,
) -> None:
    env.script.main = [
        three_spawns,
        lambda messages: output_writes(valid_records(), COMPLETE, hunter=False),
        lambda messages: text("done"),
        raises(ModelCallError(CALL_FAILED)),
    ]

    run = env.start(critic_rounds=1)

    result = assert_kept(env, run, "model_call_failed")
    assert result.stopped_by == CALL_FAILED
    assert (result.coverage_critic, result.open_work) == (None, None)
    assert metadata_text(env, run) == (
        '{"run_status": "incomplete", "incomplete_reason": "model_call_failed"}'
    )


def test_with_the_hunting_time_over_the_unfinished_units_are_deferred_and_the_result_says_so(
    env: Env, clock: Clock
) -> None:
    env.script.sub = hunter_sub
    env.script.main = hunted_then(after_the_limit(clock, raises(ModelCallError(CALL_FAILED))))

    run = env.engine().start(env.project, limited_flow(env))

    result = assert_kept(env, run, "model_call_failed")
    assert result.hunting is not None
    assert (result.hunting.reached, result.hunting.deferred_units) == (True, 2)
    ledger = ledger_of_run(env, run)
    assert [ledger[coverage_id]["status"] for coverage_id in UNIT_IDS] == [
        "covered",
        "deferred",
        "deferred",
    ]
