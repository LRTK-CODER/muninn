import json
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar

import pytest
from langgraph.checkpoint.memory import MemorySaver

from demo import SCHEMAS, Files, Summary, create_project, demo_model, write_flow
from fakes import FakeProvider, ScriptedChatModel, provider_for, text, tool_call
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.core.errors import (
    FlowLoadError,
    ModelUnavailableError,
    RunInProgressError,
    RunNotResumableError,
)
from muninn.core.flow import load_flow
from muninn.core.models import Billing, NodeStatus, Project, Run, RunStatus
from muninn.core.results import NodeResult
from muninn.core.usage import Usage, UsageWindow
from muninn.flow.ports import NodeFinished, NodeProgress, NodeStarted, RunEvent, UsageLimitReached
from muninn.flow.runner import Engine
from sample_prices import sample_prices

RESETS_AT = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)


@dataclass
class Env:
    store: LocalRunStore
    project: Project
    model: ScriptedChatModel
    engine: Engine
    flow_path: Path


@pytest.fixture
def env(muninn_home: Path, tmp_path: Path) -> Iterator[Env]:
    store = LocalRunStore(muninn_home)
    project = create_project(store, tmp_path)
    model = demo_model()
    with open_checkpointer(muninn_home) as saver:
        yield Env(
            store=store,
            project=project,
            model=model,
            engine=Engine(store, provider_for(model), saver, SCHEMAS, prices=sample_prices()),
            flow_path=write_flow(tmp_path / "flow"),
        )


def start(env: Env) -> str:
    flow = load_flow(env.flow_path, SCHEMAS)
    return env.engine.start(env.project, flow).id


def node_statuses(env: Env, run_id: str) -> dict[str, NodeStatus]:
    return {n.node_id: n.status for n in env.store.list_node_runs(run_id)}


def test_a_flow_runs_to_the_end_and_records_every_node(env: Env) -> None:
    run = env.engine.start(env.project, load_flow(env.flow_path, SCHEMAS))

    assert run.status is RunStatus.SUCCEEDED
    assert run.stop_reason is None
    assert run.ended_at is not None
    nodes = {n.node_id: n for n in env.store.list_node_runs(run.id)}
    assert [n.position for n in nodes.values()] == [0, 1, 2]
    assert all(n.status is NodeStatus.SUCCEEDED for n in nodes.values())
    assert all(
        n.model == "codex:scripted" and n.billing is Billing.SUBSCRIPTION for n in nodes.values()
    )
    assert all(n.started_at and n.ended_at and n.ended_at >= n.started_at for n in nodes.values())
    assert env.store.read_flow(run.id).startswith("{")


def test_an_agent_reads_files_through_tools_and_answers_in_its_schema(env: Env) -> None:
    run_id = start(env)

    result = env.store.read_node_result(run_id, "list")
    assert result == {"schema": "files/1", "files": ["README.md", "api_views/"]}
    messages = env.store.read_messages(run_id, "list")
    assert [m["role"] for m in messages] == [
        "system",
        "muninn",
        "assistant",
        "tool",
        "assistant",
        "tool",
        "assistant",
        "muninn",
        "assistant",
    ]
    assert messages[0]["content"] == "LIST"
    assert messages[2]["tool_calls"] == [{"id": "c1", "name": "list_files", "args": {"path": "."}}]
    assert messages[3]["content"] == "README.md\napi_views/"
    assert (
        messages[5]["content"]
        == "api_views/users.py (3 lines)\n1: @token_required\n2: def users(): ..."
    )
    assert all("at" in m for m in messages)


def test_later_nodes_receive_the_results_of_earlier_ones(env: Env) -> None:
    run_id = start(env)

    auth = env.store.read_node_result(run_id, "auth")
    assert auth is not None
    assert auth["schema"] == "endpoint-auth/1"
    assert "['README.md', 'api_views/']" in auth["endpoints"][0]["reason"]
    context = env.store.read_messages(run_id, "report")[1]
    assert context["role"] == "muninn"
    assert '"schema": "endpoint-auth/1"' in context["content"]
    assert env.store.read_node_result(run_id, "report") == {
        "schema": "summary/1",
        "text": "1 endpoint reviewed",
    }


def test_tokens_and_tool_calls_are_summed_from_usage_metadata(env: Env) -> None:
    run_id = start(env)

    nodes = {n.node_id: n for n in env.store.list_node_runs(run_id)}
    assert (nodes["list"].input_tokens, nodes["list"].output_tokens, nodes["list"].tool_calls) == (
        100 + 100 + 100 + 7,
        10 + 10 + 5 + 3,
        2,
    )
    assert nodes["report"].tool_calls == 0
    assert nodes["list"].cost_usd == pytest.approx((307 * 1 + 28 * 2) / 1_000_000)


def test_a_priced_model_gives_each_node_the_exact_list_price_of_its_tokens(
    env: Env, tmp_path: Path
) -> None:
    flow = load_flow(write_flow(tmp_path / "priced", "codex:gpt-5.6-sol"), SCHEMAS)
    run_id = env.engine.start(env.project, flow).id

    nodes = {n.node_id: n for n in env.store.list_node_runs(run_id)}
    assert nodes["list"].cost_usd == pytest.approx((307 * 4 + 28 * 20) / 1_000_000)
    assert nodes["report"].cost_usd == pytest.approx((107 * 4 + 8 * 20) / 1_000_000)
    assert all(n.billing is Billing.SUBSCRIPTION for n in nodes.values())
    usage = env.store.read_messages(run_id, "report")[2]["usage"]
    assert usage == {"input_tokens": 100, "output_tokens": 5, "cost_usd": pytest.approx(0.0005)}


def test_a_failed_node_stops_the_run_and_resume_reruns_only_that_node(env: Env) -> None:
    env.model.failing.add("AUTH")
    failed = env.engine.start(env.project, load_flow(env.flow_path, SCHEMAS))

    assert failed.status is RunStatus.FAILED
    assert failed.stop_reason is not None
    assert failed.stop_reason.startswith("node auth failed:")
    assert node_statuses(env, failed.id) == {
        "list": NodeStatus.SUCCEEDED,
        "auth": NodeStatus.FAILED,
        "report": NodeStatus.PENDING,
    }
    [auth] = [n for n in env.store.list_node_runs(failed.id) if n.node_id == "auth"]
    assert auth.error is not None
    assert "model unavailable" in auth.error
    assert env.store.read_node_result(failed.id, "auth") is None

    env.model.failing.clear()
    env.model.calls.clear()
    resumed = env.engine.resume(failed.id)

    assert resumed.status is RunStatus.SUCCEEDED
    assert resumed.stop_reason is None
    assert set(env.model.calls) == {"AUTH", "REPORT"}
    assert all(s is NodeStatus.SUCCEEDED for s in node_statuses(env, failed.id).values())
    assert env.store.read_node_result(failed.id, "report") is not None


def test_a_usage_limit_stops_the_run_and_resume_continues_from_that_node(env: Env) -> None:
    env.model.limited.add("AUTH")
    stopped = env.engine.start(env.project, load_flow(env.flow_path, SCHEMAS))

    assert stopped.status is RunStatus.STOPPED
    assert stopped.stop_reason == "usage limit reached for AUTH"
    assert node_statuses(env, stopped.id) == {
        "list": NodeStatus.SUCCEEDED,
        "auth": NodeStatus.FAILED,
        "report": NodeStatus.PENDING,
    }

    env.model.limited.clear()
    env.model.calls.clear()
    resumed = env.engine.resume(stopped.id)

    assert resumed.status is RunStatus.SUCCEEDED
    assert set(env.model.calls) == {"AUTH", "REPORT"}


def test_a_node_whose_saved_result_no_longer_validates_reruns_with_everything_after_it(
    env: Env,
) -> None:
    run_id = start(env)
    env.model.calls.clear()

    class FilesWithCount(Files):
        count: int

    stricter: dict[str, type[NodeResult]] = {**SCHEMAS, "files": FilesWithCount}
    stricter_engine = Engine(
        env.engine.store,
        env.engine.provider,
        env.engine.checkpointer,
        stricter,
        prices=sample_prices(),
    )
    original = env.model.answer
    env.model.answer = lambda messages: (
        {"files": ["a"], "count": 1} if messages[0].text == "LIST" else original(messages)
    )

    resumed = stricter_engine.resume(run_id)

    assert resumed.status is RunStatus.SUCCEEDED
    assert set(env.model.calls) == {"LIST", "AUTH", "REPORT"}
    assert env.store.read_node_result(run_id, "list") == {
        "schema": "files/1",
        "files": ["a"],
        "count": 1,
    }


def test_resume_keeps_nodes_that_still_validate(env: Env) -> None:
    run_id = start(env)
    env.model.calls.clear()

    class SummaryWithNote(Summary):
        note: str

    stricter: dict[str, type[NodeResult]] = {**SCHEMAS, "summary": SummaryWithNote}
    engine = Engine(
        env.engine.store,
        env.engine.provider,
        env.engine.checkpointer,
        stricter,
        prices=sample_prices(),
    )

    engine.resume(run_id)

    assert set(env.model.calls) == {"REPORT"}


def test_a_finished_run_has_nothing_to_resume(env: Env) -> None:
    run_id = start(env)

    with pytest.raises(RunNotResumableError, match="nothing to resume"):
        env.engine.resume(run_id)


def test_resume_survives_a_failure_in_the_first_node(env: Env) -> None:
    env.model.failing.add("LIST")
    failed = env.engine.start(env.project, load_flow(env.flow_path, SCHEMAS))
    env.model.failing.clear()

    resumed = env.engine.resume(failed.id)

    assert resumed.status is RunStatus.SUCCEEDED


def test_an_answer_that_breaks_the_schema_fails_the_node(env: Env) -> None:
    env.model.answer = lambda messages: {"unexpected": True}

    run = env.engine.start(env.project, load_flow(env.flow_path, SCHEMAS))

    assert run.status is RunStatus.FAILED
    assert run.stop_reason is not None
    assert "does not match files/1" in run.stop_reason
    assert env.store.read_node_result(run.id, "list") is None


def test_a_tool_that_the_node_does_not_list_is_refused_to_the_model(env: Env) -> None:
    env.model.respond = lambda messages: (
        text("ok")
        if any(m.type == "tool" for m in messages)
        else tool_call("grep", {"pattern": "x"})
    )
    env.model.answer = lambda messages: {"files": []}

    run_id = start(env)

    tools = [m for m in env.store.read_messages(run_id, "list") if m["role"] == "tool"]
    assert [m["content"] for m in tools] == ["error: no such tool"]


def test_the_flow_is_saved_with_its_prompts_inlined(env: Env) -> None:
    run_id = start(env)

    saved = json.loads(env.store.read_flow(run_id))
    assert [n["prompt"] for n in saved["nodes"]] == ["LIST", "AUTH", "REPORT"]


def test_a_provider_without_the_model_stops_before_any_run_is_recorded(env: Env) -> None:
    engine = Engine(
        env.store,
        FakeProvider(unavailable="no codex yet"),
        env.engine.checkpointer,
        SCHEMAS,
        prices=sample_prices(),
    )

    with pytest.raises(ModelUnavailableError, match="no codex yet"):
        engine.start(env.project, load_flow(env.flow_path, SCHEMAS))

    assert env.store.list_runs() == []


def test_a_model_without_a_price_stops_start_before_any_run_is_recorded(env: Env) -> None:
    engine = Engine(env.store, env.engine.provider, env.engine.checkpointer, SCHEMAS, prices={})

    with pytest.raises(ModelUnavailableError, match=r"node list uses codex:scripted.*no price"):
        engine.start(env.project, load_flow(env.flow_path, SCHEMAS))

    assert env.store.list_runs() == []
    assert env.model.calls == []


def test_a_model_without_a_price_stops_resume_and_leaves_the_run_untouched(env: Env) -> None:
    env.model.failing.add("AUTH")
    failed = env.engine.start(env.project, load_flow(env.flow_path, SCHEMAS))
    env.model.failing.clear()
    env.model.calls.clear()
    before = node_statuses(env, failed.id)
    engine = Engine(env.store, env.engine.provider, env.engine.checkpointer, SCHEMAS, prices={})

    with pytest.raises(ModelUnavailableError, match=r"node auth uses codex:scripted.*no price"):
        engine.resume(failed.id)

    assert env.model.calls == []
    assert env.store.get_run(failed.id) == failed
    assert node_statuses(env, failed.id) == before


def test_resume_without_the_checkpoints_says_so(env: Env) -> None:
    run_id = start(env)

    engine = Engine(env.store, env.engine.provider, MemorySaver(), SCHEMAS, prices=sample_prices())

    with pytest.raises(RunNotResumableError, match="no checkpoint before node 'list'"):
        engine.resume(run_id)


def test_a_failed_rerun_leaves_no_stale_artifacts_in_the_nodes_after_it(env: Env) -> None:
    run_id = start(env)

    class FilesWithCount(Files):
        count: int

    stricter: dict[str, type[NodeResult]] = {**SCHEMAS, "files": FilesWithCount}
    engine = Engine(
        env.store,
        env.engine.provider,
        env.engine.checkpointer,
        stricter,
        prices=sample_prices(),
    )
    env.model.failing.add("LIST")

    resumed = engine.resume(run_id)

    assert resumed.status is RunStatus.FAILED
    for node_id in ("list", "auth", "report"):
        assert env.store.read_node_result(run_id, node_id) is None
    for node_id in ("auth", "report"):
        assert env.store.read_messages(run_id, node_id) == []
    assert set(node_statuses(env, run_id).values()) == {NodeStatus.FAILED, NodeStatus.PENDING}


def test_resume_needs_providers_only_for_the_nodes_it_reruns(env: Env) -> None:
    both = provider_for(env.model, frozenset({"codex", "anthropic"}))
    env.flow_path.write_text(
        env.flow_path.read_text().replace(
            "  - id: list\n", "  - id: list\n    model: anthropic:scripted\n"
        ),
        encoding="utf-8",
    )
    env.model.failing.add("AUTH")
    engine = Engine(env.store, both, env.engine.checkpointer, SCHEMAS, prices=sample_prices())
    failed = engine.start(env.project, load_flow(env.flow_path, SCHEMAS))
    env.model.failing.clear()

    resumed = Engine(
        env.store,
        env.engine.provider,
        env.engine.checkpointer,
        SCHEMAS,
        prices=sample_prices(),
    ).resume(failed.id)

    assert resumed.status is RunStatus.SUCCEEDED


def test_a_node_id_longer_than_the_storage_limit_is_rejected_at_load(env: Env) -> None:
    long_id = "n" * 65
    env.flow_path.write_text(
        env.flow_path.read_text().replace("id: list", f"id: {long_id}"), encoding="utf-8"
    )

    with pytest.raises(FlowLoadError, match=r"nodes\.0\.id"):
        load_flow(env.flow_path, SCHEMAS)


def test_the_observer_sees_each_node_start_progress_and_finish(env: Env) -> None:
    events: list[RunEvent] = []
    engine = replace(env.engine, observer=events.append)

    engine.start(env.project, load_flow(env.flow_path, SCHEMAS))

    assert [e for e in events if isinstance(e, NodeStarted)] == [
        NodeStarted("list", 0, 3),
        NodeStarted("auth", 1, 3),
        NodeStarted("report", 2, 3),
    ]
    listing = [e for e in events if isinstance(e, NodeProgress) and e.node_id == "list"]
    assert [e.tool for e in listing] == [None, "list_files", None, "read_file", None, None]
    assert listing[-1] == NodeProgress("list", None, 307, 28, 2)
    done = [e for e in events if isinstance(e, NodeFinished)]
    assert [(e.node_id, e.status, e.error) for e in done] == [
        ("list", NodeStatus.SUCCEEDED, None),
        ("auth", NodeStatus.SUCCEEDED, None),
        ("report", NodeStatus.SUCCEEDED, None),
    ]
    assert (done[0].input_tokens, done[0].output_tokens, done[0].tool_calls) == (307, 28, 2)
    assert events[0] == NodeStarted("list", 0, 3)
    assert isinstance(events[-1], NodeFinished)


def test_the_observer_sees_a_failure_and_a_resume_reports_the_real_position(env: Env) -> None:
    events: list[RunEvent] = []
    engine = replace(env.engine, observer=events.append)
    env.model.failing.add("AUTH")
    run = engine.start(env.project, load_flow(env.flow_path, SCHEMAS))

    failure = events[-1]
    assert isinstance(failure, NodeFinished)
    assert (failure.node_id, failure.status) == ("auth", NodeStatus.FAILED)
    assert failure.error == "model unavailable for AUTH"

    env.model.failing.clear()
    events.clear()
    engine.resume(run.id)

    assert [e for e in events if isinstance(e, NodeStarted)] == [
        NodeStarted("auth", 1, 3),
        NodeStarted("report", 2, 3),
    ]


def test_progress_and_finish_events_carry_the_latest_usage_the_model_reported(env: Env) -> None:
    def usage() -> Usage | None:
        return (UsageWindow(300, len(env.model.calls) / 100, RESETS_AT),)

    events: list[RunEvent] = []
    engine = replace(
        env.engine, provider=provider_for(env.model, usage=usage), observer=events.append
    )

    engine.start(env.project, load_flow(env.flow_path, SCHEMAS))

    listing = [e for e in events if isinstance(e, NodeProgress) and e.node_id == "list"]
    ratios = [e.usage[0].used_ratio for e in listing if e.usage]
    assert len(ratios) == len(listing)
    assert ratios == sorted(ratios)
    assert 0 < ratios[0] < ratios[-1]
    done = [e for e in events if isinstance(e, NodeFinished)]
    assert done[-1].usage == (UsageWindow(300, len(env.model.calls) / 100, RESETS_AT),)


def test_events_have_no_usage_when_the_model_measures_none(env: Env) -> None:
    events: list[RunEvent] = []
    engine = replace(env.engine, observer=events.append)

    engine.start(env.project, load_flow(env.flow_path, SCHEMAS))

    assert all(e.usage is None for e in events if isinstance(e, NodeProgress | NodeFinished))


def test_a_node_stopped_by_a_usage_limit_still_reports_the_usage(env: Env) -> None:
    window = UsageWindow(10080, 1.0, RESETS_AT)
    events: list[RunEvent] = []
    engine = replace(
        env.engine,
        provider=provider_for(env.model, usage=lambda: (window,)),
        observer=events.append,
    )
    env.model.limited.add("AUTH")

    run = engine.start(env.project, load_flow(env.flow_path, SCHEMAS))

    assert run.status is RunStatus.STOPPED
    [failure] = [event for event in events if isinstance(event, NodeFinished)][-1:]
    assert failure.usage == (window,)


def test_a_run_stopped_by_a_usage_limit_tells_the_observer_when_access_comes_back(
    env: Env,
) -> None:
    events: list[RunEvent] = []
    engine = replace(env.engine, observer=events.append)
    env.model.limited.add("AUTH")
    env.model.resets_at = RESETS_AT

    run = engine.start(env.project, load_flow(env.flow_path, SCHEMAS))

    assert run.status is RunStatus.STOPPED
    assert [event for event in events if isinstance(event, UsageLimitReached)] == [
        UsageLimitReached(RESETS_AT)
    ]


def test_an_observer_told_of_a_usage_limit_already_finds_the_run_stopped(env: Env) -> None:
    seen: list[Run] = []

    def observe(event: RunEvent) -> None:
        if isinstance(event, UsageLimitReached):
            seen.extend(env.store.list_runs())

    engine = replace(env.engine, observer=observe)
    env.model.limited.add("AUTH")
    env.model.resets_at = RESETS_AT

    engine.start(env.project, load_flow(env.flow_path, SCHEMAS))

    [told] = seen
    assert told.status is RunStatus.STOPPED, "the observer found the run still recorded as running"
    assert told.stop_reason == "usage limit reached for AUTH"


def change_prompt(env: Env, name: str, prompt: str) -> None:
    (env.flow_path.parent / "prompts" / f"{name}.md").write_text(prompt, encoding="utf-8")


def rerun(env: Env, source: str, from_node: str) -> Run:
    return env.engine.rerun(source, load_flow(env.flow_path, SCHEMAS), from_node)


def test_a_rerun_reuses_earlier_results_and_runs_the_node_on_with_the_new_prompt(
    env: Env,
) -> None:
    source = start(env)
    env.model.calls.clear()
    change_prompt(env, "report", "REPORT2")

    run = rerun(env, source, "report")

    assert run.status is RunStatus.SUCCEEDED
    assert run.id != source
    assert set(env.model.calls) == {"REPORT2"}
    assert run.note == f"rerun of {source} from report"
    assert (run.project, run.source_snapshot) == (
        env.store.get_run(source).project,
        env.store.get_run(source).source_snapshot,
    )
    assert run.flow_sha256 != env.store.get_run(source).flow_sha256
    assert [n["prompt"] for n in json.loads(env.store.read_flow(run.id))["nodes"]] == [
        "LIST",
        "AUTH",
        "REPORT2",
    ]
    assert env.store.read_messages(run.id, "report")[0]["content"] == "REPORT2"
    assert node_statuses(env, run.id) == dict.fromkeys(
        ("list", "auth", "report"), NodeStatus.SUCCEEDED
    )


def test_a_rerun_from_the_middle_runs_that_node_and_every_later_one(env: Env) -> None:
    source = start(env)
    env.model.calls.clear()
    change_prompt(env, "report", "REPORT2")

    run = rerun(env, source, "auth")

    assert run.status is RunStatus.SUCCEEDED
    assert set(env.model.calls) == {"AUTH", "REPORT2"}
    report = env.store.read_node_result(run.id, "report")
    assert report == {"schema": "summary/1", "text": "1 endpoint reviewed"}


def test_a_rerun_from_the_first_node_runs_everything(env: Env) -> None:
    source = start(env)
    env.model.calls.clear()

    run = rerun(env, source, "list")

    assert run.status is RunStatus.SUCCEEDED
    assert set(env.model.calls) == {"LIST", "AUTH", "REPORT"}
    assert env.store.read_node_result(run.id, "report") is not None


def test_a_rerun_copies_the_earlier_nodes_and_leaves_the_source_run_alone(env: Env) -> None:
    source = start(env)
    issue = {"where": "auth[0]", "message": "line 9 is past the end of the file"}
    env.store.write_node_issues(source, "auth", [issue])
    env.model.answer = lambda messages: {"text": "done"}
    run_before = env.store.get_run(source)
    flow_before = env.store.read_flow(source)
    rows_before = env.store.list_node_runs(source)
    results = {n: env.store.read_node_result(source, n) for n in ("list", "auth", "report")}
    messages = {n: env.store.read_messages(source, n) for n in ("list", "auth", "report")}

    run = rerun(env, source, "report")

    for node_id in ("list", "auth"):
        assert env.store.read_node_result(run.id, node_id) == results[node_id]
        assert env.store.read_messages(run.id, node_id) == messages[node_id]
    assert env.store.read_node_issues(run.id, "auth") == [issue]
    assert env.store.read_node_issues(run.id, "list") == []
    copied = {n.node_id: n for n in env.store.list_node_runs(run.id)}
    originals = {n.node_id: n for n in rows_before}
    for node_id in ("list", "auth"):
        assert copied[node_id] == replace(originals[node_id], run_id=run.id)
    assert "line 9 is past the end of the file" in json.dumps(
        env.store.read_messages(run.id, "report")
    )
    assert env.store.read_node_result(run.id, "report") == {"schema": "summary/1", "text": "done"}
    assert env.store.get_run(source) == run_before
    assert env.store.read_flow(source) == flow_before
    assert env.store.list_node_runs(source) == rows_before
    for node_id in ("list", "auth", "report"):
        assert env.store.read_node_result(source, node_id) == results[node_id]
        assert env.store.read_messages(source, node_id) == messages[node_id]


def test_a_rerun_that_cannot_work_is_refused_before_any_model_call(env: Env) -> None:
    source = start(env)
    env.model.calls.clear()
    renamed = env.flow_path.read_text().replace("id: list", "id: files")
    env.flow_path.write_text(renamed, encoding="utf-8")

    with pytest.raises(RunNotResumableError, match="no node 'nope'"):
        rerun(env, source, "nope")
    with pytest.raises(RunNotResumableError, match=r"node 0 is 'files' here but 'list'"):
        rerun(env, source, "report")
    env.flow_path.write_text(renamed.replace("id: files", "id: list"), encoding="utf-8")
    env.store.reset_node(source, "auth")
    with pytest.raises(RunNotResumableError, match="no saved result for node 'auth'"):
        rerun(env, source, "report")

    assert env.model.calls == []
    assert [r.id for r in env.store.list_runs()] == [source]


def test_a_rerun_refuses_a_saved_result_that_no_longer_validates(env: Env) -> None:
    source = start(env)
    env.model.calls.clear()

    class FilesWithCount(Files):
        count: int

    stricter: dict[str, type[NodeResult]] = {**SCHEMAS, "files": FilesWithCount}
    engine = replace(env.engine, schemas=stricter)

    with pytest.raises(RunNotResumableError, match="saved result of node 'list'"):
        engine.rerun(source, load_flow(env.flow_path, stricter), "auth")

    assert env.model.calls == []


def test_a_rerun_without_a_price_stops_before_any_run_is_recorded(env: Env) -> None:
    source = start(env)
    engine = replace(env.engine, prices={})

    with pytest.raises(ModelUnavailableError, match="no price"):
        engine.rerun(source, load_flow(env.flow_path, SCHEMAS), "auth")

    assert [r.id for r in env.store.list_runs()] == [source]


def test_a_run_in_progress_in_another_process_cannot_be_rerun(env: Env) -> None:
    source = start(env)

    with env.store.hold_run(env.store.get_run(source)), pytest.raises(RunInProgressError):
        rerun(env, source, "report")

    assert [r.id for r in env.store.list_runs()] == [source]


def test_a_rerun_that_stops_midway_resumes_like_any_other_run(env: Env) -> None:
    source = start(env)
    env.model.calls.clear()
    env.model.failing.add("AUTH")

    stopped = rerun(env, source, "auth")

    assert stopped.status is RunStatus.FAILED
    assert node_statuses(env, stopped.id) == {
        "list": NodeStatus.SUCCEEDED,
        "auth": NodeStatus.FAILED,
        "report": NodeStatus.PENDING,
    }
    env.model.failing.clear()
    env.model.calls.clear()

    resumed = env.engine.resume(stopped.id)

    assert resumed.status is RunStatus.SUCCEEDED
    assert set(env.model.calls) == {"AUTH", "REPORT"}
    assert env.store.read_node_result(stopped.id, "report") is not None


def test_a_rerun_from_the_first_node_that_stops_resumes_like_any_other_run(env: Env) -> None:
    source = start(env)
    env.model.failing.add("AUTH")
    stopped = rerun(env, source, "list")
    env.model.failing.clear()
    env.model.calls.clear()

    resumed = env.engine.resume(stopped.id)

    assert resumed.status is RunStatus.SUCCEEDED
    assert set(env.model.calls) == {"AUTH", "REPORT"}


def test_a_rerun_can_itself_be_rerun(env: Env) -> None:
    source = start(env)
    first = rerun(env, source, "report")
    env.model.calls.clear()
    change_prompt(env, "report", "REPORT3")

    second = rerun(env, first.id, "report")

    assert second.status is RunStatus.SUCCEEDED
    assert set(env.model.calls) == {"REPORT3"}
    assert second.note == f"rerun of {first.id} from report"


class FilesV2(Files):
    version: ClassVar[int] = 2


def test_a_rerun_whose_copied_result_goes_stale_resumes_from_that_node(
    env: Env, muninn_home: Path
) -> None:
    source = start(env)
    env.model.failing.add("REPORT")
    stopped = rerun(env, source, "report")
    env.model.failing.clear()
    env.model.calls.clear()
    newer: dict[str, type[NodeResult]] = {**SCHEMAS, "files": FilesV2}

    with open_checkpointer(muninn_home) as saver:
        engine = Engine(env.store, provider_for(env.model), saver, newer, prices=sample_prices())
        resumed = engine.resume(stopped.id)

    assert resumed.status is RunStatus.SUCCEEDED
    assert set(env.model.calls) == {"LIST", "AUTH", "REPORT"}
    assert (env.store.read_node_result(stopped.id, "list") or {})["schema"] == "files/2"
