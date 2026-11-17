from pathlib import Path
from typing import Any, ClassVar

import pytest
from langchain_core.messages import BaseMessage
from typer.testing import CliRunner

from demo import SCHEMAS, create_project
from fakes import ScriptedChatModel, provider_for, text
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.flow import load_flow
from muninn.core.models import RunStatus
from muninn.core.results import Endpoints, Evidence, NodeResult
from muninn.flow.runner import Engine
from sample_prices import sample_prices

PLACE = {"file": "api_views/users.py", "line": 1}

FLOW = """\
name: old
model: codex:scripted
nodes:
  - id: endpoints
    kind: agent
    prompt: prompts/endpoints.md
    output: endpoints
  - id: report
    kind: agent
    prompt: prompts/report.md
    output: summary
"""


class EndpointsV1(NodeResult):
    name: ClassVar[str] = "endpoints"
    version: ClassVar[int] = 1

    endpoints: list[dict[str, Any]]


def answer(version: int) -> Any:
    def respond(messages: list[BaseMessage]) -> dict[str, Any]:
        if messages[0].text == "REPORT":
            return {"text": "done"}
        base = {"method": "GET", "path": "/users", "evidence": [PLACE]}
        if version == 1:
            return {"endpoints": [base]}
        return {
            "endpoints": [
                {**base, "summary": "Lists users.", "parameters": [], "request_body": None}
            ]
        }

    return respond


@pytest.fixture
def flow_path(tmp_path: Path) -> Path:
    directory = tmp_path / "flow"
    (directory / "prompts").mkdir(parents=True)
    (directory / "prompts" / "endpoints.md").write_text("ENDPOINTS", encoding="utf-8")
    (directory / "prompts" / "report.md").write_text("REPORT", encoding="utf-8")
    (directory / "flow.yaml").write_text(FLOW, encoding="utf-8")
    return directory / "flow.yaml"


def test_a_run_saved_with_endpoints_version_one_resumes_from_the_endpoints_node(
    muninn_home: Path, tmp_path: Path, flow_path: Path
) -> None:
    store = LocalRunStore(muninn_home)
    project = create_project(store, tmp_path)
    old_schemas: dict[str, type[NodeResult]] = {**SCHEMAS, "endpoints": EndpointsV1}
    model = ScriptedChatModel(respond=lambda _: text("ok"), answer=answer(1))
    with open_checkpointer(muninn_home) as saver:
        started = Engine(
            store, provider_for(model), saver, old_schemas, prices=sample_prices()
        ).start(project, load_flow(flow_path, old_schemas))
        assert started.status is RunStatus.SUCCEEDED
        saved = store.read_node_result(started.id, "endpoints")
        assert saved is not None
        assert saved["schema"] == "endpoints/1"
        model.calls.clear()
        model.answer = answer(2)

        resumed = Engine(store, provider_for(model), saver, SCHEMAS, prices=sample_prices()).resume(
            started.id
        )

    assert resumed.status is RunStatus.SUCCEEDED
    assert model.calls[0] == "ENDPOINTS"
    result = Endpoints.from_json(store.read_node_result(started.id, "endpoints") or {})
    assert result.endpoints[0].summary == "Lists users."
    assert result.endpoints[0].evidence == [Evidence(file="api_views/users.py", line=1)]
    assert store.read_node_result(started.id, "report") == {"schema": "summary/1", "text": "done"}


def test_a_run_saved_with_the_old_report_result_still_shows_and_resumes(
    muninn_home: Path, tmp_path: Path, flow_path: Path
) -> None:
    flow_path.write_text(FLOW.replace("output: summary", "output: report"), encoding="utf-8")
    store = LocalRunStore(muninn_home)
    project = create_project(store, tmp_path)
    model = ScriptedChatModel(respond=lambda _: text("ok"), answer=answer(2))
    with open_checkpointer(muninn_home) as saver:
        engine = Engine(store, provider_for(model), saver, prices=sample_prices())
        model.failing.add("REPORT")
        failed = engine.start(project, load_flow(flow_path))
        assert failed.status is RunStatus.FAILED
        model.failing.clear()

        resumed = engine.resume(failed.id)

    assert resumed.status is RunStatus.SUCCEEDED
    assert store.read_node_result(failed.id, "report") == {"schema": "report/1", "text": "done"}
    shown = CliRunner().invoke(app, ["node", "show", failed.id, "report"])
    assert shown.exit_code == 0, shown.output
    assert "report/1" in shown.output
