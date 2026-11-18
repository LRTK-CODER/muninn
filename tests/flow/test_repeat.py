from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import BaseMessage

from demo import create_project
from fakes import ScriptedChatModel, provider_for, text
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.core.errors import FlowLoadError
from muninn.core.flow import AgentNode, Flow, load_flow
from muninn.core.models import NodeStatus, Project, RunStatus
from muninn.flow.runner import Engine
from sample_prices import sample_prices

PLACE = {"file": "api_views/users.py", "line": 1}
NEAR = {"file": "api_views/users.py", "line": 3}

FLOW = """\
name: repeated
model: codex:scripted
nodes:
  - id: vulnerabilities
    kind: agent
    prompt: prompts/vulnerabilities.md
    output: findings
REPEAT"""


def finding(title: str, cwe: int, place: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": title,
        "kind": "k",
        "cwe": cwe,
        "location": place,
        "endpoint": None,
        "reason": "r",
        "evidence": [place],
    }


FIRST = {"findings": [finding("SQL injection", 89, PLACE)]}
SECOND = {"findings": [finding("SQL injection again", 89, NEAR), finding("Open admin", 862, PLACE)]}


class Env:
    def __init__(self, store: LocalRunStore, project: Project, directory: Path) -> None:
        self.store, self.project, self.directory = store, project, directory
        self.seen: list[list[BaseMessage]] = []
        self.answers = [FIRST, SECOND]
        self.fail_at: int | None = None
        self.engine: Engine

    def start(self, repeat: int | None) -> tuple[str, RunStatus, str | None]:
        extra = "" if repeat is None else f"    repeat: {repeat}\n"
        path = self.directory / "flow.yaml"
        path.write_text(FLOW.replace("REPEAT", extra), encoding="utf-8")
        run = self.engine.start(self.project, load_flow(path))
        return run.id, run.status, run.stop_reason


@pytest.fixture
def env(muninn_home: Path, tmp_path: Path) -> Iterator[Env]:
    directory = tmp_path / "flow"
    (directory / "prompts").mkdir(parents=True)
    (directory / "prompts" / "vulnerabilities.md").write_text("VULNERABILITIES", encoding="utf-8")
    store = LocalRunStore(muninn_home)
    current = Env(store, create_project(store, tmp_path), directory)

    def answer(messages: Sequence[BaseMessage]) -> dict[str, Any]:
        current.seen.append(list(messages))
        if current.fail_at == len(current.seen):
            raise RuntimeError("model unavailable in this pass")
        return current.answers[min(len(current.seen), len(current.answers)) - 1]

    model = ScriptedChatModel(
        respond=lambda messages: text(f"reply {len(current.seen) + 1}"), answer=answer
    )
    with open_checkpointer(muninn_home) as saver:
        current.engine = Engine(store, provider_for(model), saver, prices=sample_prices())
        yield current


def test_a_repeated_node_runs_the_agent_again_on_a_fresh_conversation(env: Env) -> None:
    env.start(repeat=2)

    first, second = env.seen
    assert any("reply 1" in message.text for message in first)
    assert second[0].text == "VULNERABILITIES"
    assert not any("reply 1" in message.text for message in second)
    assert len(second) == len(first)


def test_a_repeated_node_stores_one_merged_result(env: Env) -> None:
    run_id, status, _ = env.start(repeat=2)

    assert status is RunStatus.SUCCEEDED
    result = env.store.read_node_result(run_id, "vulnerabilities")
    assert result is not None
    assert [(f["title"], f["cwe"]) for f in result["findings"]] == [
        ("SQL injection", 89),
        ("Open admin", 862),
    ]
    assert env.store.read_node_issues(run_id, "vulnerabilities") == []


def test_a_repeated_node_has_one_row_with_the_tokens_of_every_pass(env: Env) -> None:
    run_id, _, _ = env.start(repeat=1)
    [once] = env.store.list_node_runs(run_id)

    run_id, _, _ = env.start(repeat=2)

    [twice] = env.store.list_node_runs(run_id)
    assert (twice.input_tokens, twice.output_tokens) == (
        2 * once.input_tokens,
        2 * once.output_tokens,
    )
    assert twice.cost_usd == pytest.approx(2 * (once.cost_usd or 0))
    assert twice.status is NodeStatus.SUCCEEDED


def test_the_stored_conversation_marks_where_a_new_pass_begins(env: Env) -> None:
    run_id, _, _ = env.start(repeat=2)

    messages = env.store.read_messages(run_id, "vulnerabilities")
    marks = [i for i, m in enumerate(messages) if m["content"] == "pass 2 of 2"]
    assert len(marks) == 1
    [mark] = marks
    assert messages[mark]["role"] == "muninn"
    assert messages[0]["role"] == messages[mark + 1]["role"] == "system"
    assert {m["role"] for m in messages} <= {"system", "muninn", "assistant", "tool"}


def test_a_failure_in_a_later_pass_fails_the_node(env: Env) -> None:
    env.fail_at = 2

    run_id, status, reason = env.start(repeat=2)

    assert status is RunStatus.FAILED
    assert reason is not None
    assert reason.startswith("node vulnerabilities failed:")
    [row] = env.store.list_node_runs(run_id)
    assert row.status is NodeStatus.FAILED
    assert env.store.read_node_result(run_id, "vulnerabilities") is None


def test_a_node_without_repeat_runs_once_and_stores_what_it_always_did(env: Env) -> None:
    run_id, status, _ = env.start(repeat=None)

    assert status is RunStatus.SUCCEEDED
    assert len(env.seen) == 1
    assert '"repeat"' not in env.store.read_flow(run_id)
    messages = env.store.read_messages(run_id, "vulnerabilities")
    assert not any(m["content"].startswith("pass ") for m in messages)
    result = env.store.read_node_result(run_id, "vulnerabilities")
    assert result is not None
    assert [f["title"] for f in result["findings"]] == ["SQL injection"]


def test_a_finding_cited_outside_the_project_does_not_hide_the_same_flaw_cited_properly(
    env: Env,
) -> None:
    lost = {"file": f"/{PLACE['file']}", "line": 1}
    bad = {"findings": [finding("SQL injection", 89, lost)]}
    good = {"findings": [finding("SQL injection", 89, PLACE)]}
    env.answers = [bad, bad, bad, good]

    run_id, status, _ = env.start(repeat=2)

    assert status is RunStatus.SUCCEEDED
    result = env.store.read_node_result(run_id, "vulnerabilities")
    assert result is not None
    assert [f["location"]["file"] for f in result["findings"]] == [lost["file"], PLACE["file"]]
    issues = env.store.read_node_issues(run_id, "vulnerabilities")
    assert [issue["where"] for issue in issues] == [
        "findings[0].location",
        "findings[0].evidence[0]",
    ]


def test_a_flow_that_repeats_a_node_that_cannot_merge_is_refused_before_any_model_call(
    env: Env,
) -> None:
    flow = Flow(
        name="unmergeable",
        model="codex:scripted",
        nodes=[AgentNode(id="listing", kind="agent", prompt="LIST", output="endpoints", repeat=2)],
    )

    with pytest.raises(FlowLoadError, match=r"nodes\.0\.repeat.*'listing'.*'endpoints'"):
        env.engine.start(env.project, flow)

    assert env.seen == []
    assert env.store.list_runs() == []
