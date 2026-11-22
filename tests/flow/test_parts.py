import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import BaseMessage, HumanMessage, ToolMessage

from demo import create_project
from fakes import ScriptedChatModel, text
from muninn.adapters.run_store import LocalRunStore
from muninn.core.flow import AgentNode
from muninn.core.models import Run, RunStatus
from muninn.core.results import CONTROL_NAMES, EndpointControls, Endpoints
from muninn.flow.agent import AgentAnswer, AgentError, AgentTask, run_agent
from muninn.flow.ports import StructuredOutput
from muninn.flow.transcript import Transcript
from sample_prices import sample_price

RUN_ID = "20261114-153012-7f3a"
NODE = AgentNode(id="controls", kind="agent", prompt="CONTROLS", output="endpoint-controls")
NAME_LINE = re.compile(r"^- ([A-Z]+ /\S*)$", re.MULTILINE)

Give = Callable[[list[str], int], dict[str, Any]]


def name(number: int) -> str:
    return f"GET /items/{number}"


def listed_endpoints(count: int) -> dict[str, Any]:
    endpoints = [
        {
            "method": "GET",
            "path": f"/items/{number}",
            "summary": "s",
            "evidence": [{"file": "app.py", "line": 1}],
            "parameters": [],
            "request_body": None,
        }
        for number in range(1, count + 1)
    ]
    return {"schema": "endpoints/2", "endpoints": endpoints}


def entry(endpoint: str, **cells: str) -> dict[str, Any]:
    method, path = endpoint.split(" ")
    controls = dict.fromkeys(CONTROL_NAMES, "not_applicable") | cells
    return {"method": method, "path": path, "kinds": ["read"], "controls": controls}


def given(*entries: dict[str, Any]) -> dict[str, Any]:
    return {"endpoints": list(entries)}


def asked_names(message: str) -> list[str]:
    return NAME_LINE.findall(message)


def lines_of_app(path: str) -> int | None:
    return 100


@pytest.fixture
def store(muninn_home: Path, tmp_path: Path) -> LocalRunStore:
    store = LocalRunStore(muninn_home)
    project = create_project(store, tmp_path)
    store.save_run(
        Run(
            id=RUN_ID,
            project=project.name,
            flow_name="demo",
            flow_sha256="f" * 64,
            source_snapshot=project.source_snapshot,
            status=RunStatus.RUNNING,
            started_at=datetime.now(UTC),
        )
    )
    return store


@pytest.fixture(params=list(StructuredOutput))
def structured_output(request: pytest.FixtureRequest) -> StructuredOutput:
    output: StructuredOutput = request.param
    return output


class Session:
    def __init__(
        self, store: LocalRunStore, structured_output: StructuredOutput, count: int
    ) -> None:
        self.output = structured_output
        self.count = count
        self.sent: list[BaseMessage] = []
        self.model = ScriptedChatModel(
            respond=lambda _: text("The source is read."),
            answer=self._answer,
            structured_output=structured_output,
        )
        self.transcript = Transcript(store, RUN_ID, "controls", price=sample_price("gpt-5.6-sol"))
        self.script: Give = lambda names, call: given()

    def _answer(self, messages: Sequence[BaseMessage]) -> dict[str, Any]:
        self.sent.append(messages[-1])
        return self.script(asked_names(messages[-1].text), len(self.sent))

    def run(self, *, listed: bool = True) -> AgentAnswer:
        earlier = {"endpoints": listed_endpoints(self.count)} if listed else {}
        task = AgentTask(
            node=NODE,
            schema=EndpointControls,
            earlier=earlier,
            earlier_issues={},
            source_lines=lines_of_app,
        )
        return run_agent(task, self.model, [], self.transcript, self.output)

    def said(self, call: int) -> str:
        return self.sent[call - 1].text


def names_of(answer: AgentAnswer) -> list[str]:
    return [f"{e.method} {e.path}" for e in table_of(answer).endpoints]


def table_of(answer: AgentAnswer) -> EndpointControls:
    return EndpointControls.from_json(answer.result)


def session(store: LocalRunStore, structured_output: StructuredOutput, count: int) -> Session:
    return Session(store, structured_output, count)


def test_a_table_longer_than_a_part_arrives_in_parts_and_ends_complete(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = session(store, structured_output, 60)
    run.script = lambda names, call: given(*(entry(n) for n in names))

    answer = run.run()

    assert len(run.sent) == 3
    assert answer.issues == []
    assert names_of(answer) == [name(n) for n in range(1, 61)]
    assert asked_names(run.said(1)) == [name(n) for n in range(1, 26)]
    assert "60 entries" in run.said(1)
    assert asked_names(run.said(2)) == [name(n) for n in range(26, 51)]
    assert "muninn kept 25 of 60 entries" in run.said(2)
    assert asked_names(run.said(3)) == [name(n) for n in range(51, 61)]
    assert "muninn kept 50 of 60 entries" in run.said(3)
    assert "Give only these entries" in run.said(3)


def test_the_feedback_answers_a_tool_call_as_a_tool_result_and_a_reply_as_a_message(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = session(store, structured_output, 30)
    run.script = lambda names, call: given(*(entry(n) for n in names))

    run.run()

    feedback = run.sent[1]
    if structured_output is StructuredOutput.STRICT_TOOL:
        assert isinstance(feedback, ToolMessage)
        assert feedback.tool_call_id == "final"
    else:
        assert type(feedback) is HumanMessage


def test_entries_a_part_leaves_out_are_named_again_before_the_next_ones(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = session(store, structured_output, 30)

    def give(names: list[str], call: int) -> dict[str, Any]:
        return given(*(entry(n) for n in (names[:20] if call == 1 else names)))

    run.script = give

    answer = run.run()

    assert len(run.sent) == 2
    assert asked_names(run.said(1)) == [name(n) for n in range(1, 26)]
    assert asked_names(run.said(2)) == [name(n) for n in range(21, 31)]
    assert "muninn kept 20 of 30 entries" in run.said(2)
    assert answer.issues == []
    assert sorted(names_of(answer)) == sorted(name(n) for n in range(1, 31))


def test_an_unreadable_cell_leaves_that_entry_out_and_only_it_is_asked_for_again(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = session(store, structured_output, 10)

    def give(names: list[str], call: int) -> dict[str, Any]:
        if call == 1:
            return given(
                *(entry(n, login="perhaps" if n == name(3) else "present app.py:2") for n in names)
            )
        return given(*(entry(n, login="missing app.py:9") for n in names))

    run.script = give

    answer = run.run()

    assert len(run.sent) == 2
    assert asked_names(run.said(2)) == [name(3)]
    assert "GET /items/3, login: 'perhaps' cannot be read" in run.said(2)
    assert "muninn kept 9 of 10 entries" in run.said(2)
    assert answer.issues == []
    by_name = {f"{e.method} {e.path}": e for e in table_of(answer).endpoints}
    assert len(by_name) == 10
    assert by_name[name(3)].controls.login.verdict == "missing"
    assert all(by_name[name(n)].controls.login.verdict == "present" for n in (1, 2, 4, 10))


def test_a_correction_replaces_only_the_entries_it_names(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = session(store, structured_output, 10)

    def give(names: list[str], call: int) -> dict[str, Any]:
        if call == 1:
            return given(
                *(
                    entry(n, role="not_applicable app.py:4" if n == name(2) else "present app.py:3")
                    for n in names
                )
            )
        return given(entry(name(2), role="missing app.py:5"))

    run.script = give

    answer = run.run()

    assert len(run.sent) == 2
    assert "GET /items/2, role: not_applicable takes no evidence" in run.said(2)
    assert asked_names(run.said(2)) == []
    assert answer.issues == []
    by_name = {f"{e.method} {e.path}": e for e in table_of(answer).endpoints}
    assert len(by_name) == 10
    assert by_name[name(2)].controls.role.verdict == "missing"
    assert by_name[name(7)].controls.role.verdict == "present"
    assert by_name[name(7)].controls.role.evidence[0].line == 3


def test_an_answer_that_does_not_parse_is_sent_back_and_the_table_so_far_is_kept(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = session(store, structured_output, 30)

    def give(names: list[str], call: int) -> dict[str, Any]:
        if call == 2:
            return {"endpoints": "not a list"}
        return given(*(entry(n) for n in names))

    run.script = give

    answer = run.run()

    assert len(run.sent) == 3
    assert "result does not match endpoint-controls/1" in run.said(3)
    assert asked_names(run.said(3)) == [name(n) for n in range(26, 31)]
    assert answer.issues == []
    assert names_of(answer) == [name(n) for n in range(1, 31)]


def test_an_answer_that_does_not_parse_asks_for_the_named_entries_again(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = session(store, structured_output, 5)

    def give(names: list[str], call: int) -> dict[str, Any]:
        return {"endpoints": "not a list"} if call == 1 else given(*(entry(n) for n in names))

    run.script = give

    answer = run.run()

    assert asked_names(run.said(2)) == [name(n) for n in range(1, 6)]
    assert answer.issues == []
    assert len(names_of(answer)) == 5


def test_a_model_that_never_gives_a_readable_answer_fails_the_node(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = session(store, structured_output, 30)
    run.script = lambda names, call: {"endpoints": "not a list"}

    with pytest.raises(AgentError, match="does not match endpoint-controls/1"):
        run.run()

    assert len(run.sent) == 5


def test_a_model_that_stops_giving_entries_ends_at_the_round_limit_with_what_it_gave(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = session(store, structured_output, 30)
    run.script = lambda names, call: given(*(entry(n) for n in names)) if call == 1 else given()

    answer = run.run()

    assert len(run.sent) == 5
    assert names_of(answer) == [name(n) for n in range(1, 26)]
    [issue] = answer.issues
    assert issue.where == EndpointControls.list_where
    assert all(name(n) in issue.message for n in range(26, 31))
    assert asked_names(run.said(5)) == [name(n) for n in range(26, 31)]


def test_an_earlier_result_with_no_endpoints_needs_no_model_call(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = session(store, structured_output, 0)

    answer = run.run()
    unlisted = session(store, structured_output, 3)
    with_no_results = unlisted.run(listed=False)

    assert run.sent == []
    assert run.model.calls == []
    assert unlisted.model.calls == []
    assert answer.result == {"schema": "endpoint-controls/1", "endpoints": []}
    assert answer.issues == []
    assert with_no_results.result == answer.result
    assert unlisted.sent == []


def test_other_results_are_not_written_in_parts(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = session(store, structured_output, 3)
    task = AgentTask(
        node=NODE,
        schema=Endpoints,
        earlier={},
        earlier_issues={},
        source_lines=lines_of_app,
    )
    one = listed_endpoints(1)
    run.script = lambda names, call: {"endpoints": one["endpoints"]}

    answer = run_agent(task, run.model, [], run.transcript, structured_output)

    assert answer.result == one
    assert len(run.sent) == 1
    assert "in parts" not in run.said(1)


def bullets(message: str) -> list[str]:
    return [line for line in message.splitlines() if line.startswith("- ")]


def test_an_entry_muninn_did_not_ask_for_is_left_out_and_does_not_stay_in_the_table(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = session(store, structured_output, 3)

    def give(names: list[str], call: int) -> dict[str, Any]:
        return given(*(entry(n) for n in [*names, *(["GET /ghost"] if call == 1 else [])]))

    run.script = give

    answer = run.run()

    assert names_of(answer) == [name(n) for n in range(1, 4)]
    assert answer.issues == []
    assert len(run.sent) == 2
    assert "GET /ghost" in run.said(2)
    assert "only the endpoints muninn names" in run.said(2)


def test_a_request_names_at_most_a_part_of_things_and_issues_come_first(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = session(store, structured_output, 30)

    def give(names: list[str], call: int) -> dict[str, Any]:
        if call == 1:
            return given(*(entry(n, role="not_applicable app.py:4") for n in names))
        wanted = re.findall(r"^- (GET /items/\d+)", run.said(call), re.MULTILINE)
        return given(*(entry(n) for n in wanted))

    run.script = give

    answer = run.run()

    assert len(bullets(run.said(2))) == 25
    assert asked_names(run.said(2)) == []
    assert len(bullets(run.said(3))) == 5
    assert asked_names(run.said(3)) == [name(n) for n in range(26, 31)]
    assert answer.issues == []
    assert len(names_of(answer)) == 30


def test_a_request_fills_what_the_issues_leave_of_the_part_with_left_out_names(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = session(store, structured_output, 60)

    def give(names: list[str], call: int) -> dict[str, Any]:
        if call == 1:
            return given(*(entry(n, role="not_applicable app.py:4") for n in names[:10]))
        wanted = re.findall(r"^- (GET /items/\d+)", run.said(call), re.MULTILINE)
        return given(*(entry(n) for n in wanted))

    run.script = give

    run.run()

    assert len(bullets(run.said(2))) == 25
    assert len(asked_names(run.said(2))) == 15
    assert asked_names(run.said(2)) == [name(n) for n in range(11, 26)]


def test_a_retry_after_an_answer_that_does_not_parse_keeps_the_corrections(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = session(store, structured_output, 5)
    correction = "GET /items/2, role: not_applicable takes no evidence"

    def give(names: list[str], call: int) -> dict[str, Any]:
        if call == 1:
            return given(
                *(
                    entry(n, role="not_applicable app.py:4" if n == name(2) else "present app.py:3")
                    for n in names
                )
            )
        if call == 2:
            return {"endpoints": "not a list"}
        return given(*(entry(n) for n in [name(2)]))

    run.script = give

    answer = run.run()

    assert len(run.sent) == 3
    assert run.said(2).count(correction) == 1
    assert run.said(3).count(correction) == 1
    assert run.said(3).index("result does not match") < run.said(3).index(correction)
    assert answer.issues == []


def test_reading_issues_of_the_last_answer_are_kept_when_the_rounds_run_out(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = session(store, structured_output, 2)
    run.script = lambda names, call: given(entry(name(1)), entry(name(1)), entry(name(2)))

    answer = run.run()

    assert len(run.sent) == 4
    assert names_of(answer) == [name(1), name(2)]
    [issue] = answer.issues
    assert issue.where == "endpoints[1]"
    assert "twice" in issue.message
