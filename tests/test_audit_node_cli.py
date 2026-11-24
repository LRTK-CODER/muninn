import json
import re
import shutil
from collections.abc import Sequence
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage
from typer.testing import CliRunner, Result

from audit_fixtures import valid_ledger, valid_records
from demo import create_project
from fakes import ScriptedChatModel, provider_for, text
from muninn.adapters.node_scripts import NodeSkillScripts
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core import skills
from muninn.core.models import RunStatus
from muninn.core.skills import skill_path

runner = CliRunner()

TASK = "Run a full audit of /target."
FINGERPRINTS = ("src-handler-missing-check", "src-parser-size-hypothesis", "src-router-auth-bypass")
FLOW = """\
name: audit
model: codex:scripted
nodes:
  - id: audit
    kind: audit
    model: codex:scripted
    skill: security-audit
    task: task.md
"""


@pytest.fixture
def skill_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bundled = tmp_path / "bundled-skills"
    shutil.copytree(skill_path("security-audit"), bundled / "security-audit")
    monkeypatch.setattr(skills, "BUNDLED_SKILLS", bundled)
    return bundled / "security-audit"


def flow_file(tmp_path: Path) -> Path:
    folder = tmp_path / "flow"
    folder.mkdir()
    (folder / "task.md").write_text(TASK, encoding="utf-8")
    (folder / "flow.yaml").write_text(FLOW, encoding="utf-8")
    return folder / "flow.yaml"


def auditor(*, writes_output: bool) -> ScriptedChatModel:
    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        first = messages[0]
        if not isinstance(first, SystemMessage) or not first.text.startswith("You are the main"):
            return text("sub-agent answer")
        if any(isinstance(message, ToolMessage) for message in messages):
            return text("audit finished")
        scripts = NodeSkillScripts(skill_path("security-audit"))
        files = {
            "coverage-ledger.json": valid_ledger(scripts, FINGERPRINTS),
            "findings.json": json.dumps(valid_records()),
            "run-metadata.json": '{"run_status": "complete"}',
        }
        if not writes_output:
            files = {"REPORT.md": "# Report\n"}
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "id": f"w{n}",
                    "name": "write_file",
                    "args": {"path": f"/output/{name}", "content": body},
                }
                for n, (name, body) in enumerate(files.items())
            ],
            usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
        )

    return ScriptedChatModel(respond=respond, answer=lambda messages: {})


def start(muninn_home: Path, tmp_path: Path, model: ScriptedChatModel) -> Result:
    create_project(LocalRunStore(muninn_home), tmp_path)
    return runner.invoke(
        app,
        ["run", "start", "demo", "--flow", str(flow_file(tmp_path))],
        obj={"model_provider": provider_for(model)},
    )


@pytest.mark.usefixtures("skill_copy")
def test_run_start_runs_an_audit_node_and_run_show_lists_it(
    muninn_home: Path, tmp_path: Path
) -> None:
    started = start(muninn_home, tmp_path, auditor(writes_output=True))

    assert started.exit_code == 0, started.output
    [run] = LocalRunStore(muninn_home).list_runs()
    assert run.status is RunStatus.SUCCEEDED
    shown = runner.invoke(app, ["run", "show", run.id])
    assert shown.exit_code == 0, shown.output
    assert "Traceback" not in shown.output
    assert node_column(shown.output) == ["Node", "audit (audit)"]
    assert "Total tokens in/out: 200/15." in shown.output


def node_column(output: str) -> list[str]:
    names: list[str] = []
    for line in output.splitlines():
        if not re.match("[│┃]", line):
            continue
        cells = [cell.strip() for cell in re.split("[│┃]", line)[1:-1]]
        if cells[1]:
            names.append(cells[0])
        elif cells[0] and names:
            names[-1] += f" {cells[0]}"
    return names


@pytest.mark.usefixtures("skill_copy")
def test_node_show_of_an_audit_node_prints_its_result_and_main_conversation(
    muninn_home: Path, tmp_path: Path
) -> None:
    start(muninn_home, tmp_path, auditor(writes_output=True))
    [run] = LocalRunStore(muninn_home).list_runs()

    shown = runner.invoke(app, ["node", "show", run.id, "audit"])

    assert shown.exit_code == 0, shown.output
    assert f"Node audit of run {run.id}: succeeded (codex:scripted, subscription" in shown.output
    assert '"schema": "audit-output/1"' in shown.output
    assert f"[muninn] {TASK}" in shown.output
    assert "call write_file(" in shown.output
    assert "[assistant] audit finished" in shown.output


def test_resume_after_the_bundled_skill_changed_is_an_error_without_a_traceback(
    muninn_home: Path, tmp_path: Path, skill_copy: Path
) -> None:
    model = auditor(writes_output=False)
    started = start(muninn_home, tmp_path, model)
    assert started.exit_code == 1, started.output
    [run] = LocalRunStore(muninn_home).list_runs()
    calls = len(model.requests)
    with (skill_copy / "SKILL.md").open("a", encoding="utf-8") as handle:
        handle.write("\nchanged\n")

    resumed = runner.invoke(
        app, ["run", "resume", run.id], obj={"model_provider": provider_for(model)}
    )

    assert resumed.exit_code == 1
    assert "but the bundled skill is now at" in " ".join(resumed.output.split())
    assert "Traceback" not in resumed.output
    assert len(model.requests) == calls
