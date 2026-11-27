from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from audit_fixtures import ALL_REFS
from benchmark.audit_run_support import (
    DEFAULT_RESULT,
    DEFAULT_SUBS,
    FLOW_JSON,
    OTHER_RUN_ID,
    RUN_ID,
    Sub,
    ToolCall,
    deferred_unit,
    record_audit_run,
    reply_path,
)
from benchmarks.audit.facts import (
    AuditRunError,
    FlowOptions,
    PhaseTime,
    RecordCounts,
    VerifierUse,
    read_audit_run,
)
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.models import NodeRun, NodeStatus

runner = CliRunner()


@pytest.fixture
def store(muninn_home: Path) -> LocalRunStore:
    return LocalRunStore(muninn_home)


def test_the_record_of_a_run_holds_what_the_store_and_the_node_folder_say(
    store: LocalRunStore, tmp_path: Path
) -> None:
    record_audit_run(store, tmp_path)

    run = read_audit_run(store, RUN_ID)

    assert run.project == "demo"
    assert run.run_id == RUN_ID
    assert run.options == FlowOptions(
        model="openai:gpt-6-luna",
        bookkeeping="muninn",
        hunting_minutes=10.0,
        max_subagents=8,
        critic_rounds=2,
    )
    assert run.end == "incomplete"
    assert run.reason == "The mandatory 10-minute hunting window expired."
    assert run.records == RecordCounts(confirmed=0, needs_validation=2, rejected=1)
    assert run.subagents == 8
    assert run.seconds == 880
    assert run.model_calls == 3
    assert run.refused_hunters == 1
    assert run.candidate_verifiers == VerifierUse(verifiers=2, seconds=107)
    assert run.record_verifiers == VerifierUse(verifiers=2, seconds=45)
    assert run.phases == (
        PhaseTime("reconnaissance", 18, 71),
        PhaseTime("hunt", 131, 302),
        PhaseTime("candidate validation", 641, 748),
        PhaseTime("record verification", 760, 805),
    )
    assert run.after_last_subagent_seconds == 75


def test_units_deferred_for_the_limit_are_counted_from_the_ledger_not_from_the_result(
    store: LocalRunStore, tmp_path: Path
) -> None:
    record_audit_run(store, tmp_path)

    run = read_audit_run(store, RUN_ID)

    assert DEFAULT_RESULT["hunting"]["deferred_units"] == 0
    assert run.deferred_units == 2, "two units carry the hunting_time_over reason; the third not"


def test_a_run_without_a_ledger_file_has_no_count_of_deferred_units(
    store: LocalRunStore, tmp_path: Path
) -> None:
    record_audit_run(store, tmp_path)
    (store.node_output(RUN_ID, "audit") or tmp_path / "missing").joinpath(
        "coverage-ledger.json"
    ).unlink()

    assert read_audit_run(store, RUN_ID).deferred_units is None


@pytest.mark.parametrize(
    "ledger_text",
    ["{not json", '{"units": []}', "[1, 2]", '[{"status": "deferred", "unresolved": 5}]', ""],
    ids=[
        "not json",
        "an object",
        "entries that are not objects",
        "unresolved is a number",
        "empty",
    ],
)
def test_a_ledger_that_cannot_be_read_has_no_count_of_deferred_units(
    store: LocalRunStore, tmp_path: Path, ledger_text: str
) -> None:
    record_audit_run(store, tmp_path)
    (store.node_output(RUN_ID, "audit") or tmp_path / "missing").joinpath(
        "coverage-ledger.json"
    ).write_text(ledger_text, encoding="utf-8")

    run = read_audit_run(store, RUN_ID)

    assert run.deferred_units is None
    assert run.model_calls == 3, "the rest of the run is still read"


def test_the_cost_is_the_text_that_run_show_prints(store: LocalRunStore, tmp_path: Path) -> None:
    record_audit_run(store, tmp_path, node_cost=0.2861)

    run = read_audit_run(store, RUN_ID)

    shown = runner.invoke(app, ["run", "show", RUN_ID])
    assert f"Cost: {run.cost}." in shown.output, shown.output
    assert run.cost == "$0.29 (api)"


def test_the_cost_says_unknown_when_a_node_has_no_cost(
    store: LocalRunStore, tmp_path: Path
) -> None:
    record_audit_run(store, tmp_path, node_cost=None)

    assert read_audit_run(store, RUN_ID).cost == "unknown"


def test_a_run_whose_audit_has_no_result_has_no_end_and_no_records(
    store: LocalRunStore, tmp_path: Path
) -> None:
    record_audit_run(store, tmp_path, result=None)

    run = read_audit_run(store, RUN_ID)

    assert (run.end, run.reason, run.records, run.refused_hunters) == (None, None, None, None)
    assert run.model_calls == 3


def test_a_run_with_no_hunting_limit_has_no_count_of_refused_hunters(
    store: LocalRunStore, tmp_path: Path
) -> None:
    result = {k: v for k, v in DEFAULT_RESULT.items() if k != "hunting"}
    record_audit_run(store, tmp_path, result=result)

    assert read_audit_run(store, RUN_ID).refused_hunters is None


def test_a_verifier_that_never_finished_counts_but_does_not_stretch_the_minutes(
    store: LocalRunStore, tmp_path: Path
) -> None:
    subs = (Sub("candidate-verifier-1", 100, 160), Sub("candidate-verifier-2", 100, None))
    record_audit_run(store, tmp_path, subs=subs)

    run = read_audit_run(store, RUN_ID)

    assert run.candidate_verifiers == VerifierUse(verifiers=2, seconds=60)
    assert run.record_verifiers is None


def test_the_minutes_of_a_verifier_tool_end_at_the_last_verifier_that_finished(
    store: LocalRunStore, tmp_path: Path
) -> None:
    subs = (
        Sub("candidate-verifier-1", 100, 130),
        Sub("candidate-verifier-2", 190, None),
    )
    record_audit_run(store, tmp_path, subs=subs)

    run = read_audit_run(store, RUN_ID)

    assert run.candidate_verifiers == VerifierUse(verifiers=2, seconds=30)


def test_the_minutes_of_a_verifier_tool_are_unknown_when_no_verifier_finished(
    store: LocalRunStore, tmp_path: Path
) -> None:
    subs = (Sub("record-verifier-1", 100, None), Sub("record-verifier-2", 110, None))
    record_audit_run(store, tmp_path, subs=subs)

    run = read_audit_run(store, RUN_ID)

    assert run.record_verifiers == VerifierUse(verifiers=2, seconds=None)


def test_a_hunter_that_was_refused_for_the_time_is_in_no_phase_and_does_not_shorten_the_tail(
    store: LocalRunStore, tmp_path: Path
) -> None:
    subs = (*DEFAULT_SUBS, Sub("hunter-late", 850, 850, refused=True))
    record_audit_run(store, tmp_path, subs=subs)

    run = read_audit_run(store, RUN_ID)

    assert run.subagents == 9
    assert PhaseTime("hunt", 131, 302) in run.phases
    assert [phase.name for phase in run.phases] == [
        "reconnaissance",
        "hunt",
        "candidate validation",
        "record verification",
    ]
    assert run.after_last_subagent_seconds == 75


def test_a_sub_agent_started_by_spawn_subagent_is_not_a_verifier_of_a_tool(
    store: LocalRunStore, tmp_path: Path
) -> None:
    subs = (
        Sub("candidate-verifier-1", 100, 160),
        Sub("candidate-verifier-2", 100, 170),
        Sub("candidate-verifier-3", 300, 400, manual=True),
        Sub("record-verifier-email", 500, 560, manual=True),
    )
    record_audit_run(store, tmp_path, subs=subs)

    run = read_audit_run(store, RUN_ID)

    assert run.subagents == 4
    assert run.candidate_verifiers == VerifierUse(verifiers=2, seconds=70)
    assert run.record_verifiers is None


def test_a_run_with_no_call_of_a_verifier_tool_has_no_verifier_rows(
    store: LocalRunStore, tmp_path: Path
) -> None:
    subs = (Sub("candidate-verifier-1", 100, 160), Sub("record-verifier-1", 200, 260))
    record_audit_run(store, tmp_path, subs=subs, calls=())

    run = read_audit_run(store, RUN_ID)

    assert (run.candidate_verifiers, run.record_verifiers) == (None, None)


def test_the_verifiers_that_a_cut_answer_leaves_out_are_found_by_when_they_started(
    store: LocalRunStore, tmp_path: Path
) -> None:
    subs = (
        Sub("candidate-verifier-1", 100, 160),
        Sub("candidate-verifier-2", 101, 170),
        Sub("candidate-verifier-3", 102, 180),
        Sub("candidate-verifier-4", 103, 175, manual=True),
        Sub("candidate-verifier-5", 400, 450),
    )
    answer = (
        "verify_candidates: 3 verifiers ran: 3 applied\n"
        f"fp-1 | candidate-verifier-1 | applied | {reply_path('candidate-verifier-1')}\n"
        "left out, no action needed: 2 applied"
    )
    calls = (
        ToolCall("verify_candidates", {"prompt": "verify"}, 95, 185, answer),
        ToolCall(
            "spawn_subagent",
            {"prompt": "check", "agent_id": "candidate-verifier-4"},
            102,
            175,
            "{}",
        ),
    )
    record_audit_run(store, tmp_path, subs=subs, calls=calls)

    run = read_audit_run(store, RUN_ID)

    assert run.candidate_verifiers == VerifierUse(verifiers=3, seconds=80)


def test_a_sub_agent_without_an_id_is_in_no_verifier_row_and_in_the_count(
    store: LocalRunStore, tmp_path: Path
) -> None:
    record_audit_run(store, tmp_path, subs=(Sub(None, 10, 20), Sub("hunter-a", 30, 40)))

    run = read_audit_run(store, RUN_ID)

    assert run.subagents == 2
    assert (run.candidate_verifiers, run.record_verifiers) == (None, None)
    assert [phase.name for phase in run.phases] == ["hunt", "other"]


def test_an_unknown_run_id_is_an_error_that_names_it(store: LocalRunStore) -> None:
    with pytest.raises(AuditRunError, match="20261127-999999-ffff"):
        read_audit_run(store, "20261127-999999-ffff")


def test_a_run_without_an_audit_node_is_an_error(store: LocalRunStore, tmp_path: Path) -> None:
    record_audit_run(store, tmp_path)
    store.save_node_run(
        NodeRun(
            run_id=RUN_ID, node_id="audit", position=0, kind="agent", status=NodeStatus.SUCCEEDED
        )
    )

    with pytest.raises(AuditRunError, match="no audit node"):
        read_audit_run(store, RUN_ID)


def test_a_run_with_two_audit_nodes_is_an_error(store: LocalRunStore, tmp_path: Path) -> None:
    record_audit_run(store, tmp_path)
    store.save_node_run(
        NodeRun(
            run_id=RUN_ID, node_id="second", position=1, kind="audit", status=NodeStatus.SUCCEEDED
        )
    )

    with pytest.raises(AuditRunError, match="more than one audit node"):
        read_audit_run(store, RUN_ID)


def test_the_options_of_a_flow_that_leaves_them_out_are_the_flow_defaults(
    store: LocalRunStore, tmp_path: Path
) -> None:
    node = {
        key: value
        for key, value in FLOW_JSON["nodes"][0].items()
        if key not in ("max_subagents", "critic_rounds", "bookkeeping", "hunting_minutes")
    }
    flow: dict[str, Any] = {**FLOW_JSON, "nodes": [node]}
    record_audit_run(store, tmp_path, flow=flow)

    assert read_audit_run(store, RUN_ID).options == FlowOptions(
        model="openai:gpt-6-luna",
        bookkeeping="agent",
        hunting_minutes=None,
        max_subagents=4,
        critic_rounds=0,
    )


def test_two_runs_of_one_project_are_read_one_by_one(store: LocalRunStore, tmp_path: Path) -> None:
    record_audit_run(store, tmp_path)
    ledger = [deferred_unit("unit-1", ALL_REFS[0], "hunting_time_over")]
    record_audit_run(store, tmp_path, run_id=OTHER_RUN_ID, ledger=ledger, model_calls=5)

    first, second = read_audit_run(store, RUN_ID), read_audit_run(store, OTHER_RUN_ID)

    assert (first.deferred_units, first.model_calls) == (2, 3)
    assert (second.deferred_units, second.model_calls) == (1, 5)
