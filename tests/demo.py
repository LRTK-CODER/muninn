import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from fakes import ScriptedChatModel, text, tool_call
from muninn.adapters.run_store import LocalRunStore
from muninn.adapters.source_snapshot import snapshot_source
from muninn.core.models import Project
from muninn.core.results import RESULT_SCHEMAS, NodeResult


class Files(NodeResult):
    name: ClassVar[str] = "files"
    version: ClassVar[int] = 1

    files: list[str]


class Summary(NodeResult):
    name: ClassVar[str] = "summary"
    version: ClassVar[int] = 1

    text: str


SCHEMAS: dict[str, type[NodeResult]] = {**RESULT_SCHEMAS, "files": Files, "summary": Summary}

FLOW = """\
name: demo
model: MODEL
nodes:
  - id: list
    kind: agent
    prompt: prompts/list.md
    tools: [list_files, read_file]
    output: files
  - id: auth
    kind: agent
    prompt: prompts/auth.md
    tools: [grep]
    output: endpoint-auth
  - id: report
    kind: agent
    prompt: prompts/report.md
    output: summary
"""


def write_flow(directory: Path, model: str = "codex:scripted") -> Path:
    (directory / "prompts").mkdir(parents=True)
    for name in ("list", "auth", "report"):
        (directory / "prompts" / f"{name}.md").write_text(name.upper(), encoding="utf-8")
    path = directory / "flow.yaml"
    path.write_text(FLOW.replace("MODEL", model), encoding="utf-8")
    return path


def write_source(source: Path) -> Path:
    (source / "api_views").mkdir(parents=True)
    (source / "README.md").write_text("demo\n", encoding="utf-8")
    (source / "api_views" / "users.py").write_text(
        "@token_required\ndef users(): ...\ndef books(): ...\n", encoding="utf-8"
    )
    return source


def create_project(store: LocalRunStore, root: Path, name: str = "demo") -> Project:
    source = write_source(root / "source")
    project = Project(
        name=name,
        source=str(source),
        source_snapshot=snapshot_source(source, store.source_dir(name)),
        created_at=datetime.now(UTC),
    )
    store.add_project(project)
    return project


def _tool_outputs(messages: Sequence[BaseMessage]) -> list[str]:
    return [message.text for message in messages if isinstance(message, ToolMessage)]


def _respond(messages: Sequence[BaseMessage]) -> AIMessage:
    prompt, outputs = messages[0].text, _tool_outputs(messages)
    if prompt == "LIST":
        if not outputs:
            return tool_call("list_files", {"path": "."})
        if len(outputs) == 1:
            return tool_call("read_file", {"path": "api_views/users.py", "end_line": 2}, "c2")
        return text("The source has one view module.")
    if prompt == "AUTH":
        return (
            text("Checked the decorators.")
            if outputs
            else tool_call("grep", {"pattern": "token_required"})
        )
    return text("Writing the report.")


def _answer(messages: Sequence[BaseMessage]) -> dict[str, Any]:
    prompt, outputs = messages[0].text, _tool_outputs(messages)
    prefix = "Results of earlier nodes:\n"
    context = (
        json.loads(messages[1].text.removeprefix(prefix))
        if messages[1].text.startswith(prefix)
        else {}
    )
    if prompt == "LIST":
        return {"files": outputs[0].splitlines()}
    if prompt == "AUTH":
        location = outputs[0].split(":")
        return {
            "endpoints": [
                {
                    "method": "GET",
                    "path": "/users/v1",
                    "access": "authenticated",
                    "reason": f"{location[2]} guards the route; saw {context['list']['files']}",
                    "found_by": "agent",
                    "evidence": [{"file": location[0], "line": int(location[1])}],
                }
            ]
        }
    return {"text": f"{len(context['auth']['endpoints'])} endpoint reviewed"}


def demo_model() -> ScriptedChatModel:
    return ScriptedChatModel(respond=_respond, answer=_answer)
