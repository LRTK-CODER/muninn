from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import BaseMessage

from demo import create_project
from fakes import ScriptedChatModel, text
from muninn.adapters.run_store import LocalRunStore
from muninn.core.flow import AgentNode
from muninn.core.models import JsonObject, Run, RunStatus
from muninn.core.results import CONTROL_NAMES, Findings
from muninn.flow.agent import AgentAnswer, AgentTask, run_agent
from muninn.flow.ports import StructuredOutput
from muninn.flow.transcript import Transcript
from sample_prices import sample_price

RUN_ID = "20261114-153012-7f3a"
NODE = AgentNode(id="vulnerabilities", kind="agent", prompt="VULNS", output="findings")
QUESTION_START = "The controls result marked these controls as missing"

Answers = Callable[[int], dict[str, Any]]


def lines_of_app(path: str) -> int | None:
    return 100


def finding(line: int, cwe: int, file: str = "app.py") -> dict[str, Any]:
    return {
        "title": f"CWE-{cwe} at {file}:{line}",
        "kind": "flaw",
        "cwe": cwe,
        "location": {"file": file, "line": line},
        "endpoint": None,
        "reason": "r",
        "evidence": [],
    }


def given(*findings: dict[str, Any]) -> dict[str, Any]:
    return {"findings": list(findings)}


def cell(verdict: str, *lines: tuple[str, int]) -> dict[str, Any]:
    return {"verdict": verdict, "evidence": [{"file": file, "line": line} for file, line in lines]}


def controlled(path: str, **cells: dict[str, Any]) -> dict[str, Any]:
    quiet = cell("not_applicable")
    return {
        "method": "GET",
        "path": path,
        "kinds": ["read"],
        "controls": dict.fromkeys(CONTROL_NAMES, quiet) | cells,
    }


def table(*endpoints: dict[str, Any]) -> JsonObject:
    return {"schema": "endpoint-controls/1", "endpoints": list(endpoints)}


def missing_login(line: int = 10) -> JsonObject:
    return table(controlled("/items", login=cell("missing", ("app.py", line))))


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
    def __init__(self, store: LocalRunStore, structured_output: StructuredOutput) -> None:
        self.output = structured_output
        self.conversations: list[list[BaseMessage]] = []
        self.answers: Answers = lambda call: given()
        self.model = ScriptedChatModel(
            respond=lambda _: text("The source is read."),
            answer=self._answer,
            structured_output=structured_output,
        )
        self.transcript = Transcript(
            store, RUN_ID, "vulnerabilities", price=sample_price("gpt-5.6-sol")
        )

    def _answer(self, messages: Sequence[BaseMessage]) -> dict[str, Any]:
        self.conversations.append(list(messages))
        return self.answers(len(self.conversations))

    def run(self, earlier: dict[str, JsonObject]) -> AgentAnswer:
        task = AgentTask(
            node=NODE,
            schema=Findings,
            earlier=earlier,
            earlier_issues={},
            source_lines=lines_of_app,
        )
        return run_agent(task, self.model, [], self.transcript, self.output)

    def question(self) -> str:
        return self.conversations[1][-1].text


def found_at(answer: AgentAnswer) -> list[tuple[str, int, int]]:
    result = Findings.from_json(answer.result)
    return [(f.location.file, f.location.line, f.cwe) for f in result.findings]


def test_later_nodes_get_the_view_of_a_controls_table_and_not_the_table(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = Session(store, structured_output)
    controls = table(
        controlled(
            "/items",
            login=cell("present", ("app.py", 3)),
            ownership=cell("missing", ("app.py", 10)),
            file=cell("not_applicable"),
        )
    )

    run.run({"controls": controls})

    context = run.conversations[0][1].text
    assert '"missing": {' in context
    assert '"ownership": [\n' in context
    assert "app.py:10" in context
    assert '"kinds": [\n' in context
    assert "present" not in context
    assert "not_applicable" not in context
    assert '"verdict"' not in context


def test_a_result_the_schemas_do_not_know_or_that_does_not_validate_is_shown_as_it_is(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = Session(store, structured_output)
    unknown: JsonObject = {"schema": "mystery/1", "verdict": "present"}
    broken: JsonObject = {"schema": "endpoint-controls/1", "endpoints": "none"}

    run.run({"a": unknown, "b": broken})

    context = run.conversations[0][1].text
    assert '"mystery/1"' in context
    assert '"verdict": "present"' in context
    assert '"endpoints": "none"' in context


def test_a_missing_control_with_no_finding_near_it_is_asked_about_once_and_the_answer_is_added(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = Session(store, structured_output)
    run.answers = lambda call: given(finding(50, 89)) if call == 1 else given(finding(10, 306))

    answer = run.run({"controls": missing_login()})

    assert len(run.conversations) == 2
    assert run.question().startswith(QUESTION_START)
    assert "- GET /items, login: app.py:10" in run.question()
    assert "Give only the findings you add" in run.question()
    assert found_at(answer) == [("app.py", 50, 89), ("app.py", 10, 306)]
    assert answer.issues == []


@pytest.mark.parametrize(("line", "cwe"), [(10, 306), (13, 306), (7, 306)])
def test_a_finding_within_three_lines_with_a_cwe_of_the_control_covers_the_lead(
    store: LocalRunStore, structured_output: StructuredOutput, line: int, cwe: int
) -> None:
    run = Session(store, structured_output)
    run.answers = lambda call: given(finding(line, cwe))

    answer = run.run({"controls": missing_login()})

    assert len(run.conversations) == 1
    assert found_at(answer) == [("app.py", line, cwe)]


@pytest.mark.parametrize(
    ("line", "cwe", "file"),
    [(13, 639, "app.py"), (14, 306, "app.py"), (6, 306, "app.py"), (10, 306, "other.py")],
)
def test_a_finding_of_another_control_or_further_away_or_in_another_file_does_not_cover_it(
    store: LocalRunStore,
    structured_output: StructuredOutput,
    line: int,
    cwe: int,
    file: str,
) -> None:
    run = Session(store, structured_output)
    run.answers = lambda call: given(finding(line, cwe, file)) if call == 1 else given()

    run.run({"controls": missing_login()})

    assert len(run.conversations) == 2
    assert "- GET /items, login: app.py:10" in run.question()


def test_the_same_file_written_another_way_is_the_same_file(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = Session(store, structured_output)
    run.answers = lambda call: given(finding(11, 306, "./app.py"))

    run.run({"controls": missing_login()})

    assert len(run.conversations) == 1


def test_only_the_leads_without_a_finding_are_listed_and_each_line_once(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = Session(store, structured_output)
    run.answers = lambda call: given(finding(10, 306)) if call == 1 else given()
    controls = table(
        controlled(
            "/items",
            login=cell("missing", ("app.py", 10), ("app.py", 40), ("app.py", 40)),
            ownership=cell("missing", ("app.py", 40)),
            role=cell("present", ("app.py", 60)),
        )
    )

    run.run({"controls": controls})

    listed = [line for line in run.question().splitlines() if line.startswith("- ")]
    assert listed == ["- GET /items, login: app.py:40", "- GET /items, ownership: app.py:40"]


def test_no_controls_result_means_no_second_look(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = Session(store, structured_output)
    run.answers = lambda call: given(finding(50, 89))

    answer = run.run({})

    assert len(run.conversations) == 1
    assert found_at(answer) == [("app.py", 50, 89)]


def test_a_controls_table_with_no_missing_cell_means_no_second_look(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = Session(store, structured_output)

    run.run({"controls": table(controlled("/items", login=cell("present", ("app.py", 3))))})

    assert len(run.conversations) == 1


def test_an_answer_that_does_not_parse_leaves_the_result_as_it_was(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = Session(store, structured_output)
    run.answers = lambda call: given(finding(50, 89)) if call == 1 else {"unexpected": True}

    answer = run.run({"controls": missing_login()})

    assert len(run.conversations) == 2
    assert found_at(answer) == [("app.py", 50, 89)]
    assert answer.issues == []


def test_an_added_finding_that_repeats_one_already_there_is_not_added_twice(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = Session(store, structured_output)
    run.answers = lambda call: (
        given(finding(50, 89))
        if call == 1
        else given(finding(50, 89, "./app.py"), finding(10, 306), finding(10, 306))
    )

    answer = run.run({"controls": missing_login()})

    assert found_at(answer) == [("app.py", 50, 89), ("app.py", 10, 306)]
    assert answer.issues == []


def test_the_issues_of_the_merged_result_are_returned(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = Session(store, structured_output)
    run.answers = lambda call: given(finding(50, 89)) if call == 1 else given(finding(500, 306))

    answer = run.run({"controls": missing_login()})

    assert found_at(answer) == [("app.py", 50, 89), ("app.py", 500, 306)]
    assert [issue.where for issue in answer.issues] == ["findings[1].location"]


def test_the_second_look_goes_back_on_the_last_answer_and_is_not_reviewed(
    store: LocalRunStore, structured_output: StructuredOutput
) -> None:
    run = Session(store, structured_output)
    run.answers = lambda call: given(finding(50, 89)) if call == 1 else given(finding(500, 306))

    run.run({"controls": missing_login()})

    assert len(run.conversations) == 2
    roles = [message.type for message in run.conversations[1]]
    assert roles[-2] == "ai"
    assert run.conversations[1][-1].type == (
        "tool" if structured_output is StructuredOutput.STRICT_TOOL else "human"
    )
