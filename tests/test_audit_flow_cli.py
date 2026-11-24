import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from langchain_openai.chatgpt_oauth import _ChatGPTToken, _FileChatGPTOAuthTokenProvider
from typer.testing import CliRunner, Result

from audit_fixtures import needs_node, valid_ledger, valid_records
from demo import create_project
from fake_codex import FakeCodex, Reply, batched_call_reply, fake_codex, id_token, text_reply
from muninn.adapters.codex import CodexProvider, auth_path
from muninn.adapters.node_scripts import NodeSkillScripts
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.flow import BUNDLED_FLOWS
from muninn.core.models import NodeStatus, Run, RunStatus, SubagentStatus
from muninn.core.results import AuditOutput
from muninn.core.skills import skill_path
from muninn.flow.audit_check import check_audit_output

runner = CliRunner()

FINGERPRINTS = ("src-handler-missing-check", "src-parser-size-hypothesis", "src-router-auth-bypass")
SKILL_FILE = "/skills/security-audit/SKILL.md"
SUB_PROMPT = "UNIT-1 check api_views/users.py for a missing authorization check."
SUB_RESULT = "api_views/users.py has no authorization check on users()."
REPORT = "# Audit report\n\nOne unit was checked.\n"
REPORT_NAME = "REPORT.md"
OUTPUT_FILES = ["REPORT.md", "coverage-ledger.json", "findings.json", "run-metadata.json"]


def last_call(payload: dict[str, Any]) -> str | None:
    names = [item["name"] for item in payload["input"] if item.get("type") == "function_call"]
    return names[-1] if names else None


def tool_results(payload: dict[str, Any]) -> list[str]:
    return [
        str(item["output"])
        for item in payload["input"]
        if item.get("type") == "function_call_output"
    ]


def output_files(metadata: dict[str, Any], report: str) -> dict[str, str]:
    scripts = NodeSkillScripts(skill_path("security-audit"))
    return {
        "run-metadata.json": json.dumps(metadata),
        "coverage-ledger.json": valid_ledger(scripts, FINGERPRINTS),
        "findings.json": json.dumps(valid_records()),
        REPORT_NAME: report,
    }


def auditor(files: dict[str, str]) -> Callable[[dict[str, Any]], Reply]:
    writes = [
        ("write_file", {"path": f"/output/{name}", "content": body}) for name, body in files.items()
    ]
    spawn = {
        "role": "research",
        "prompt": SUB_PROMPT,
        "attachments": [{"path": "/target/api_views/users.py"}],
    }
    after: dict[str | None, Reply | None] = {
        None: batched_call_reply([("read_file", {"path": SKILL_FILE, "end_line": 5})]),
        "read_file": batched_call_reply([("spawn_subagent", spawn)]),
        "spawn_subagent": batched_call_reply(writes),
        "write_file": batched_call_reply([("sort_coverage_ledger", {})]),
        "sort_coverage_ledger": batched_call_reply(
            [("validate_coverage_ledger", {}), ("validate_findings", {})]
        ),
        "validate_findings": None,
    }

    def script(payload: dict[str, Any]) -> Reply:
        if str(payload["instructions"]).startswith("You are a research sub-agent"):
            return text_reply(SUB_RESULT)
        reply = after[last_call(payload)]
        return text_reply("The audit is finished.") if reply is None else reply

    return script


@pytest.fixture
def server(muninn_home: Path) -> Iterator[FakeCodex]:
    _FileChatGPTOAuthTokenProvider(path=auth_path(muninn_home)).save(
        _ChatGPTToken(
            access_token="FAKE-ACCESS",
            refresh_token="FAKE-REFRESH",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            account_id="acct-fake",
            id_token=id_token(),
        )
    )
    with fake_codex() as fake:
        yield fake


@dataclass(frozen=True, slots=True)
class Audited:
    server: FakeCodex
    store: LocalRunStore
    result: Result
    run: Run

    def show(self) -> Result:
        return runner.invoke(app, ["run", "show", self.run.id])

    @property
    def output_folder(self) -> Path:
        folder = self.store.node_output(self.run.id, "audit")
        assert folder is not None
        return folder


def run_audit_flow(
    server: FakeCodex,
    muninn_home: Path,
    tmp_path: Path,
    files: dict[str, str] | None = None,
) -> Audited:
    store = LocalRunStore(muninn_home)
    create_project(store, tmp_path)
    server.script = auditor(files or output_files({"run_status": "complete"}, REPORT))
    provider = CodexProvider(muninn_home, server.client(), server.token_url)
    result = runner.invoke(
        app, ["run", "start", "demo", "--flow", "audit"], obj={"model_provider": provider}
    )
    match = re.search(r"Run (\d{8}-\d{6}-[0-9a-f]{4}):", result.output)
    assert match, result.output
    return Audited(server, store, result, store.get_run(match.group(1)))


@pytest.fixture
def audited(server: FakeCodex, muninn_home: Path, tmp_path: Path) -> Audited:
    return run_audit_flow(server, muninn_home, tmp_path)


@needs_node
def test_the_bundled_audit_flow_runs_to_an_output_that_passes_the_real_validators(
    audited: Audited,
) -> None:
    store, run = audited.store, audited.run

    assert audited.result.exit_code == 0, audited.result.output
    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert run.flow_name == "audit"
    saved = store.read_node_result(run.id, "audit")
    assert saved is not None
    assert saved["schema"] == "audit-output/1"
    output = AuditOutput.from_json(saved)
    assert (output.run_status, output.subagents, output.files) == ("complete", 1, OUTPUT_FILES)
    assert output.ledger is not None
    assert output.ledger.passed
    assert output.findings is not None
    assert output.findings.passed
    scripts = NodeSkillScripts(skill_path("security-audit"))
    check = check_audit_output(audited.output_folder, scripts)
    assert check.problems == []
    [sub] = store.list_subagents(run.id, "audit")
    assert (sub.role, sub.status) == ("research", SubagentStatus.DONE)
    [node] = store.list_node_runs(run.id)
    assert node.status is NodeStatus.SUCCEEDED


@needs_node
def test_the_main_agent_gets_the_task_text_and_the_run_facts_as_its_first_message(
    audited: Audited,
) -> None:
    run = audited.run
    first = audited.server.requests[0].payload["input"][0]["content"]
    task = (BUNDLED_FLOWS / "audit" / "task.md").read_text(encoding="utf-8")

    assert first == (
        f"{task.rstrip()}\n\n"
        "Run facts from muninn:\n"
        "- The repository name is demo.\n"
        f"- The source ref is {run.source_snapshot}.\n"
        "- /target is a snapshot of the source, not a Git repository: there is no commit, no "
        "dirty state and no remote."
    )
    assert run.source_snapshot.startswith("content-sha256:")


@needs_node
def test_the_sub_agent_gets_its_prompt_and_the_attached_file_and_the_main_agent_sees_its_reply(
    audited: Audited,
) -> None:
    requests = [seen.payload for seen in audited.server.requests]
    sub_inputs = [
        payload
        for payload in requests
        if str(payload["instructions"]).startswith("You are a research sub-agent")
    ]

    [sub] = sub_inputs
    [message] = sub["input"]
    assert message["content"].startswith(SUB_PROMPT)
    assert "@token_required" in message["content"]
    assert any(SUB_RESULT in result for result in tool_results(requests[-1]))
    validator_results = [r for r in tool_results(requests[-1]) if r.startswith("exit code")]
    assert [result.splitlines()[0] for result in validator_results] == ["exit code 0"] * 2


def without(files: dict[str, str], name: str) -> dict[str, str]:
    return {key: value for key, value in files.items() if key != name}


@needs_node
def test_run_show_prints_the_report_after_the_tables_under_a_heading_naming_the_node(
    audited: Audited,
) -> None:
    shown = audited.show()

    assert shown.exit_code == 0, shown.output
    assert shown.output.startswith(f"Run {audited.run.id}: succeeded\n")
    lines = shown.output.splitlines()
    heading = lines.index("Report of audit node audit (REPORT.md):")
    assert heading > max(n for n, line in enumerate(lines) if "Sub-agents of audit" in line)
    assert lines[heading + 1 :] == ["", "# Audit report", "", "One unit was checked."]


@needs_node
def test_run_show_says_when_a_finished_audit_wrote_no_report(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    files = without(output_files({"run_status": "complete"}, REPORT), REPORT_NAME)
    audited = run_audit_flow(server, muninn_home, tmp_path, files)

    shown = audited.show()

    assert audited.run.status is RunStatus.SUCCEEDED, audited.run.stop_reason
    assert shown.output.endswith("\nAudit node audit wrote no REPORT.md.\n")
    assert "Report of audit node" not in shown.output


@needs_node
def test_run_show_of_an_incomplete_audit_starts_with_the_reason(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    metadata = {"run_status": "incomplete", "incomplete_reason": "the budget of the run ran out"}
    audited = run_audit_flow(server, muninn_home, tmp_path, output_files(metadata, REPORT))

    shown = audited.show()

    assert audited.run.status is RunStatus.SUCCEEDED, audited.run.stop_reason
    assert shown.output.splitlines()[:2] == [
        "Audit node audit ended incomplete: the budget of the run ran out",
        f"Run {audited.run.id}: succeeded",
    ]
    assert "# Audit report" in shown.output


@needs_node
def test_run_show_of_a_failed_audit_prints_no_report(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    audited = run_audit_flow(server, muninn_home, tmp_path, {REPORT_NAME: REPORT})

    shown = audited.show()

    assert audited.run.status is RunStatus.FAILED
    assert (audited.output_folder / REPORT_NAME).read_text(encoding="utf-8") == REPORT
    assert shown.output.startswith(f"Run {audited.run.id}: failed\n")
    assert "# Audit report" not in shown.output
    assert "REPORT.md" not in shown.output


@needs_node
def test_run_show_writes_out_a_control_character_of_the_report_and_of_the_reason(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    metadata = {"run_status": "incomplete", "incomplete_reason": "stopped\x1b[2J\nby the budget"}
    report = "# Report\x1b[31m\n\nline\x07\n"
    audited = run_audit_flow(server, muninn_home, tmp_path, output_files(metadata, report))

    shown = audited.show()

    assert shown.exit_code == 0, shown.output
    assert "\x1b" not in shown.output
    assert "\x07" not in shown.output
    assert shown.output.startswith("Audit node audit ended incomplete: stopped\\x1b[2J by the")
    assert "# Report\\x1b[31m" in shown.output
    assert "line\\x07" in shown.output
