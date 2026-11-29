import fcntl
import json
import os
import re
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from langchain_openai.chatgpt_oauth import _ChatGPTToken, _FileChatGPTOAuthTokenProvider
from typer.testing import CliRunner, Result

from audit_fixtures import (
    ALL_REFS,
    confirmed_record,
    hunter_candidate,
    hunter_entry,
    hunter_reply,
    needs_node,
    needs_validation_record,
    new_unit_arguments,
    valid_ledger,
    valid_records,
)
from demo import SCHEMAS, create_project, demo_model, write_flow
from fake_codex import FakeCodex, Reply, batched_call_reply, fake_codex, id_token, text_reply
from fakes import provider_for
from muninn.adapters.codex import CodexProvider, auth_path
from muninn.adapters.node_scripts import NodeSkillScripts
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.cli.audit_output import MAX_REPORT_CHARACTERS
from muninn.core.flow import BUNDLED_FLOWS, AuditNode, Flow
from muninn.core.models import NodeStatus, Run, RunStatus, SubagentStatus
from muninn.core.results import RESULT_SCHEMAS, AuditOutput, HuntingLimit
from muninn.core.skills import skill_path
from muninn.flow.audit_check import check_audit_output
from traced_memory import peak_of

runner = CliRunner()

FINGERPRINTS = ("src-handler-missing-check", "src-parser-size-hypothesis", "src-router-auth-bypass")
SKILL_FILE = "/skills/security-audit/SKILL.md"
SUB_PROMPT = "UNIT-1 check api_views/users.py for a missing authorization check."
SUB_RESULT = "api_views/users.py has no authorization check on users()."
REPORT = "# Audit report\n\nOne unit was checked.\n"
REPORT_NAME = "REPORT.md"
CLEAN_CRITIC = '{"missing_units": [], "reassign_ids": [], "resolved_prior_leads": [], "stop": true}'
OUTPUT_FILES = [
    "REPORT.md",
    "architecture.md",
    "coverage-ledger.json",
    "findings.json",
    "run-metadata.json",
]


def last_call(payload: dict[str, Any]) -> str | None:
    names = [item["name"] for item in payload["input"] if item.get("type") == "function_call"]
    return names[-1] if names else None


def tool_results(payload: dict[str, Any]) -> list[str]:
    return [
        str(item["output"])
        for item in payload["input"]
        if item.get("type") == "function_call_output"
    ]


SCRIPTS = NodeSkillScripts(skill_path("security-audit"))
UNIT_IDS = [SCRIPTS.coverage_id(refs) for refs in ALL_REFS]
HUNTER_REPLY = json.dumps(
    hunter_reply(
        [
            hunter_entry(unit, "candidate", (fingerprint,))
            for unit, fingerprint in zip(UNIT_IDS, FINGERPRINTS, strict=True)
        ],
        [hunter_candidate(fingerprint) for fingerprint in FINGERPRINTS],
    )
)
HUNTER_UNITS_SPAWN = {
    "role": "research",
    "prompt": SUB_PROMPT,
    "attachments": [{"path": "/target/api_views/users.py"}],
    "agent_id": "hunter-1",
    "units": UNIT_IDS,
}


def agent_output_files(metadata: dict[str, Any], report: str) -> dict[str, str]:
    return {
        "run-metadata.json": json.dumps(metadata),
        "coverage-ledger.json": valid_ledger(SCRIPTS, FINGERPRINTS),
        "findings.json": json.dumps(valid_records()),
        "architecture.md": "# Architecture\n",
        REPORT_NAME: report,
    }


def output_files(metadata: dict[str, Any], report: str) -> dict[str, str]:
    files = agent_output_files(metadata, report)
    del files["coverage-ledger.json"], files["findings.json"]
    return files


def scripted(
    after: dict[str | None, Reply | None], hunter: str
) -> Callable[[dict[str, Any]], Reply]:
    def script(payload: dict[str, Any]) -> Reply:
        if str(payload["instructions"]).startswith("You are a research sub-agent"):
            critic = "final-clean coverage critic" in str(payload["input"][0]["content"])
            return text_reply(CLEAN_CRITIC if critic else hunter)
        reply = after[last_call(payload)]
        return text_reply("The audit is finished.") if reply is None else reply

    return script


def writes_of(files: dict[str, str]) -> list[tuple[str, dict[str, Any]]]:
    return [
        ("write_file", {"path": f"/output/{name}", "content": body}) for name, body in files.items()
    ]


def agent_auditor(files: dict[str, str]) -> Callable[[dict[str, Any]], Reply]:
    spawn = {
        "role": "research",
        "prompt": SUB_PROMPT,
        "attachments": [{"path": "/target/api_views/users.py"}],
        "agent_id": "hunter-1",
    }
    after: dict[str | None, Reply | None] = {
        None: batched_call_reply([("read_file", {"path": SKILL_FILE, "end_line": 5})]),
        "read_file": batched_call_reply([("spawn_subagent", spawn)]),
        "spawn_subagent": batched_call_reply(writes_of(files)),
        "write_file": batched_call_reply([("sort_coverage_ledger", {})]),
        "sort_coverage_ledger": batched_call_reply(
            [("validate_coverage_ledger", {}), ("validate_findings", {})]
        ),
        "validate_findings": None,
    }
    return scripted(after, SUB_RESULT)


def auditor(files: dict[str, str]) -> Callable[[dict[str, Any]], Reply]:
    records = [("put_record", {"record": record}) for record in valid_records()]
    seeds = [("add_units", {"units": [new_unit_arguments(refs) for refs in ALL_REFS]})]
    after: dict[str | None, Reply | None] = {
        None: batched_call_reply([("read_file", {"path": SKILL_FILE, "end_line": 5})]),
        "read_file": batched_call_reply(seeds),
        "add_units": batched_call_reply([("spawn_subagent", HUNTER_UNITS_SPAWN)]),
        "spawn_subagent": batched_call_reply(records),
        "put_record": batched_call_reply(writes_of(files)),
        "write_file": batched_call_reply(
            [("validate_coverage_ledger", {}), ("validate_findings", {})]
        ),
        "validate_findings": None,
    }
    return scripted(after, HUNTER_REPLY)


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


AGENT_FLOW = """\
name: audit
model: codex:gpt-6-luna
nodes:
  - id: audit
    kind: audit
    model: codex:gpt-6-luna
    skill: security-audit
    task: task.md
    critic_rounds: 2
    bookkeeping: agent
"""


def agent_flow(directory: Path) -> Path:
    directory.mkdir()
    (directory / "task.md").write_text("Audit the code and write every file.\n", encoding="utf-8")
    path = directory / "flow.yaml"
    path.write_text(AGENT_FLOW, encoding="utf-8")
    return path


def run_audit_flow(
    server: FakeCodex,
    muninn_home: Path,
    tmp_path: Path,
    files: dict[str, str] | None = None,
    *,
    agent_keeps_the_files: bool = False,
    options: tuple[str, ...] = (),
) -> Audited:
    store = LocalRunStore(muninn_home)
    create_project(store, tmp_path)
    if agent_keeps_the_files:
        server.script = agent_auditor(files or {})
        flow = str(agent_flow(tmp_path / "agent-flow"))
    else:
        server.script = auditor(files or output_files({"run_status": "complete"}, REPORT))
        flow = "audit"
    provider = CodexProvider(muninn_home, server.client(), server.token_url)
    result = runner.invoke(
        app, ["run", "start", "demo", "--flow", flow, *options], obj={"model_provider": provider}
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
    assert (output.run_status, output.subagents, output.files) == ("complete", 2, OUTPUT_FILES)
    assert output.ledger is not None
    assert output.ledger.passed
    assert output.findings is not None
    assert output.findings.passed
    scripts = NodeSkillScripts(skill_path("security-audit"))
    subagents = store.list_subagents(run.id, "audit")
    started = {sub.agent_id for sub in subagents if sub.agent_id is not None}
    check = check_audit_output(audited.output_folder, scripts, started)
    assert check.problems == []
    assert [sub.agent_id for sub in subagents] == ["hunter-1", None]
    assert [(sub.role, sub.status) for sub in subagents] == [("research", SubagentStatus.DONE)] * 2
    assert output.coverage_critic is not None
    assert output.coverage_critic.model_dump() == {
        "corrections": 0,
        "missing_units": 0,
        "reassign_ids": 0,
    }
    [node] = store.list_node_runs(run.id)
    assert node.status is NodeStatus.SUCCEEDED


@needs_node
def test_the_bundled_audit_flow_ends_before_its_hunting_limit_and_run_show_says_so(
    audited: Audited,
) -> None:
    saved = audited.store.read_node_result(audited.run.id, "audit")
    assert saved is not None
    output = AuditOutput.from_json(saved)

    assert output.hunting == HuntingLimit(
        minutes=10, reached=False, deferred_units=0, refused_hunters=0
    )
    shown = audited.show()
    assert shown.exit_code == 0, shown.output
    assert (
        "Hunting time of audit node audit: limit 10 minutes, not reached, "
        "0 units deferred, 0 hunters refused"
    ) in shown.output.splitlines()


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
        and "final-clean coverage critic" not in str(payload["input"][0]["content"])
    ]

    [sub] = sub_inputs
    [message] = sub["input"]
    assert message["content"].startswith(SUB_PROMPT)
    assert "@token_required" in message["content"]
    last_main = [
        payload
        for payload in requests
        if str(payload["instructions"]).startswith("You are the main agent")
    ][-1]
    [applied] = [
        r for r in tool_results(last_main) if r.startswith("applied the reply of hunter-1")
    ]
    assert "applied the reply of hunter-1 to 3 units" in applied
    assert "u1 candidate (fp: src-handler-missing-check)" in applied
    assert "the whole reply is /replies/hunter-1.json" in applied
    validator_results = [r for r in tool_results(last_main) if r.startswith("exit code")]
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


def with_report(audited: Audited, text: str) -> None:
    (audited.output_folder / REPORT_NAME).write_text(text, encoding="utf-8")


@needs_node
def test_run_show_prints_a_report_of_exactly_the_limit_whole(audited: Audited) -> None:
    body = "x" * (MAX_REPORT_CHARACTERS - len("# Big\n\n"))
    with_report(audited, f"# Big\n\n{body}")

    shown = audited.show()

    assert shown.exit_code == 0, shown.output
    assert shown.output.rstrip("\n").endswith(body)
    assert "only the first" not in shown.output


@needs_node
def test_run_show_cuts_a_longer_report_and_says_how_to_get_all_of_it(audited: Audited) -> None:
    body = "x" * 300_000
    with_report(audited, f"# Big\n\n{body}")

    shown = audited.show()

    assert shown.exit_code == 0, shown.output
    printed = shown.output.partition("Report cut")[0]
    assert printed.count("x") == MAX_REPORT_CHARACTERS - len("# Big\n\n")
    size = len(f"# Big\n\n{body}")
    assert " ".join(shown.output.splitlines()[-1].split()) == (
        f"Report cut: it is {size} bytes and only the first 100,000 characters are shown. "
        f"To get all of it: muninn run export {audited.run.id} --format audit --out <folder>"
    )


@needs_node
def test_run_show_does_not_read_the_rest_of_a_huge_report_into_memory(audited: Audited) -> None:
    with_report(audited, "# Big\n" + "y" * 20_000_000)

    peak, shown = peak_of(audited.show)

    assert shown.exit_code == 0, shown.output
    assert peak < 10_000_000


@needs_node
def test_run_show_says_when_a_finished_audit_wrote_no_report(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    metadata = {"run_status": "incomplete", "incomplete_reason": "the budget of the run ran out"}
    files = without(output_files(metadata, REPORT), REPORT_NAME)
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


CONTROLLED = "forged\x1b[2J\x07fingerprint\u202eevil"
WRITTEN_OUT = "forged\\x1b[2J\\x07fingerprint\\u202eevil"


def refused_for_a_control_character(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> Audited:
    records = valid_records()
    records[0]["fingerprint"] = CONTROLLED
    files = agent_output_files({"run_status": "complete"}, REPORT)
    files["findings.json"] = json.dumps(records)
    audited = run_audit_flow(server, muninn_home, tmp_path, files, agent_keeps_the_files=True)
    assert audited.run.status is RunStatus.FAILED, audited.result.output
    [node] = audited.store.list_node_runs(audited.run.id)
    assert CONTROLLED in (node.error or "")
    return audited


def assert_written_out(output: str) -> None:
    assert "\x07" not in output
    assert "\u202e" not in output
    assert WRITTEN_OUT in output


@needs_node
def test_run_start_writes_out_a_control_character_of_a_refused_audit_in_its_progress_line(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    audited = refused_for_a_control_character(server, muninn_home, tmp_path)

    assert_written_out(audited.result.stderr)


@needs_node
def test_run_start_writes_out_a_control_character_of_a_refused_audit_in_its_summary(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    audited = refused_for_a_control_character(server, muninn_home, tmp_path)

    assert_written_out(audited.result.stdout)


@needs_node
def test_run_show_writes_out_a_control_character_of_a_refused_audit(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    audited = refused_for_a_control_character(server, muninn_home, tmp_path)

    assert_written_out(audited.show().output)


@needs_node
def test_node_show_writes_out_a_control_character_of_a_refused_audit(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    audited = refused_for_a_control_character(server, muninn_home, tmp_path)

    shown = runner.invoke(app, ["node", "show", audited.run.id, "audit"])

    assert_written_out(shown.output)


def export_audit(audited: Audited, destination: Path, *extra: str) -> Result:
    return runner.invoke(
        app,
        ["run", "export", audited.run.id, "--format", "audit", "--out", str(destination), *extra],
    )


def tree(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


@needs_node
@pytest.mark.parametrize("existing", ["absent", "empty"])
def test_export_audit_copies_the_output_folder_file_for_file(
    audited: Audited, tmp_path: Path, existing: str
) -> None:
    destination = tmp_path / "exported"
    if existing == "empty":
        destination.mkdir()

    result = export_audit(audited, destination)

    assert result.exit_code == 0, result.output
    assert tree(destination) == tree(audited.output_folder)
    assert sorted(tree(destination)) == OUTPUT_FILES


@needs_node
@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores folder permissions")
def test_export_audit_fills_an_existing_empty_folder_under_a_read_only_parent(
    audited: Audited, tmp_path: Path
) -> None:
    parent = tmp_path / "locked"
    destination = parent / "exported"
    destination.mkdir(parents=True)
    parent.chmod(0o555)
    try:
        result = export_audit(audited, destination)
    finally:
        parent.chmod(0o755)

    assert result.exit_code == 0, result.output
    assert tree(destination) == tree(audited.output_folder)


@needs_node
def test_export_audit_fills_the_current_folder_when_it_is_empty_and_the_destination_is_a_dot(
    audited: Audited, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)

    result = export_audit(audited, Path())

    assert result.exit_code == 0, result.output
    assert tree(here) == tree(audited.output_folder)


@needs_node
def test_export_audit_fills_an_existing_empty_folder_in_place(
    audited: Audited, tmp_path: Path
) -> None:
    destination = tmp_path / "exported"
    destination.mkdir()
    before = destination.stat().st_ino

    result = export_audit(audited, destination)

    assert result.exit_code == 0, result.output
    assert destination.stat().st_ino == before
    assert tree(destination) == tree(audited.output_folder)


@needs_node
@pytest.mark.parametrize("existing", ["absent", "empty"])
def test_export_audit_gives_the_exported_folder_the_mode_of_the_output_folder(
    audited: Audited, tmp_path: Path, existing: str
) -> None:
    audited.output_folder.chmod(0o750)
    destination = tmp_path / "deep" / "exported"
    if existing == "empty":
        destination.mkdir(parents=True)
        destination.chmod(0o700)

    result = export_audit(audited, destination)

    assert result.exit_code == 0, result.output
    assert destination.stat().st_mode & 0o7777 == 0o750


@needs_node
def test_export_audit_accepts_the_longer_option_name(audited: Audited, tmp_path: Path) -> None:
    destination = tmp_path / "exported"

    result = runner.invoke(
        app,
        ["run", "export", audited.run.id, "--format", "audit", "--output", str(destination)],
    )

    assert result.exit_code == 0, result.output
    assert sorted(tree(destination)) == OUTPUT_FILES


@needs_node
def test_export_audit_refuses_a_folder_that_is_not_empty_and_leaves_it_alone(
    audited: Audited, tmp_path: Path
) -> None:
    destination = tmp_path / "exported"
    destination.mkdir()
    (destination / "mine.txt").write_text("keep", encoding="utf-8")

    result = export_audit(audited, destination)

    assert result.exit_code == 1
    assert "is not an empty folder" in result.output
    assert "Traceback" not in result.output
    assert tree(destination) == {"mine.txt": "keep"}


@needs_node
def test_export_audit_refuses_a_destination_that_is_a_file(
    audited: Audited, tmp_path: Path
) -> None:
    destination = tmp_path / "exported"
    destination.write_text("keep", encoding="utf-8")

    result = export_audit(audited, destination)

    assert result.exit_code == 1
    assert "is not an empty folder" in result.output
    assert destination.read_text(encoding="utf-8") == "keep"


@needs_node
def test_export_audit_refuses_a_destination_inside_the_output_folder(audited: Audited) -> None:
    result = export_audit(audited, audited.output_folder / "copy")

    assert result.exit_code == 1
    assert "is inside the output folder" in result.output
    assert not (audited.output_folder / "copy").exists()


def during_the_copy(monkeypatch: pytest.MonkeyPatch, action: Callable[[], None]) -> None:
    original = shutil.copyfile
    seen: list[bool] = []

    def copyfile(source: Any, target: Any, **options: Any) -> Any:
        if not seen:
            seen.append(True)
            action()
        return original(source, target, **options)

    monkeypatch.setattr(shutil, "copyfile", copyfile)


@needs_node
@pytest.mark.parametrize("existing", ["absent", "empty"])
def test_a_second_export_to_a_folder_being_written_is_refused_and_writes_nothing(
    audited: Audited, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing: str
) -> None:
    destination = tmp_path / "exported"
    if existing == "empty":
        destination.mkdir()
    second: list[Result] = []
    during_the_copy(monkeypatch, lambda: second.append(export_audit(audited, destination)))

    first = export_audit(audited, destination)

    assert first.exit_code == 0, first.output
    assert tree(destination) == tree(audited.output_folder)
    [refused] = second
    assert refused.exit_code == 1, refused.output
    assert "Traceback" not in refused.output
    assert "another export is writing to" in " ".join(refused.output.split())
    assert "Exported" not in refused.output


@needs_node
def test_an_export_that_reports_its_files_keeps_them_when_another_export_to_the_folder_fails(
    audited: Audited, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "exported"
    second: list[Result] = []

    def export_again_then_fail() -> None:
        second.append(export_audit(audited, destination))
        raise PermissionError(13, "injected failure")

    during_the_copy(monkeypatch, export_again_then_fail)

    first = export_audit(audited, destination)

    assert first.exit_code == 1, first.output
    assert "Traceback" not in first.output
    [other] = second
    kept = tree(destination) if destination.is_dir() else {}
    reported = "Exported" in other.output
    assert not reported or kept == tree(audited.output_folder), other.output
    assert reported or kept == {}, other.output


@needs_node
def test_export_audit_does_not_merge_into_files_that_appear_before_it_locks_the_folder(
    audited: Audited, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destination = tmp_path / "exported"
    original = fcntl.flock
    seen: list[bool] = []

    def flock(descriptor: int, operation: int) -> None:
        if (
            not seen
            and destination.is_dir()
            and os.path.samestat(os.fstat(descriptor), destination.stat())
        ):
            seen.append(True)
            (destination / REPORT_NAME).write_text("OTHER", encoding="utf-8")
            (destination / "only-theirs.txt").write_text("theirs", encoding="utf-8")
        original(descriptor, operation)

    monkeypatch.setattr(fcntl, "flock", flock)

    result = export_audit(audited, destination)

    assert seen
    assert result.exit_code == 1, result.output
    assert "Traceback" not in result.output
    assert "is not an empty folder" in " ".join(result.output.split())
    assert tree(destination) == {REPORT_NAME: "OTHER", "only-theirs.txt": "theirs"}


def respelled(folder: Path) -> Path:
    parts = list(folder.parts)
    for index in range(len(parts) - 1, 0, -1):
        if parts[index].swapcase() != parts[index]:
            parts[index] = parts[index].swapcase()
            return Path(*parts)
    raise AssertionError(f"no letter to respell in {folder}")


@needs_node
def test_export_audit_refuses_a_destination_inside_the_output_folder_spelled_in_other_case(
    audited: Audited, tmp_path: Path
) -> None:
    probe = tmp_path / "Probe"
    probe.mkdir()
    if not (tmp_path / "pROBE").exists():
        pytest.skip("this filesystem tells upper case from lower case")
    folder = audited.output_folder
    before = tree(folder)
    destination = respelled(folder) / "copy"

    result = export_audit(audited, destination)

    assert result.exit_code == 1, result.output
    assert "is inside the output folder" in result.output
    assert tree(folder) == before
    assert not (folder / "copy").exists()


@needs_node
def test_export_audit_refuses_a_destination_that_is_a_symbolic_link_to_an_empty_folder(
    audited: Audited, tmp_path: Path
) -> None:
    target = tmp_path / "empty"
    target.mkdir()
    destination = tmp_path / "link"
    destination.symlink_to(target, target_is_directory=True)

    result = export_audit(audited, destination)

    assert result.exit_code == 1, result.output
    assert "is not an empty folder" in result.output
    assert list(target.iterdir()) == []


@needs_node
def test_export_audit_with_fail_on_is_a_wrong_option_and_writes_nothing(
    audited: Audited, tmp_path: Path
) -> None:
    destination = tmp_path / "exported"

    result = export_audit(audited, destination, "--fail-on", "findings")

    assert result.exit_code == 2
    assert "--fail-on" in result.output
    assert not destination.exists()


@needs_node
def test_export_audit_without_a_folder_is_a_wrong_option(audited: Audited) -> None:
    result = runner.invoke(app, ["run", "export", audited.run.id, "--format", "audit"])

    assert result.exit_code == 2
    assert "--out" in result.output


def test_export_audit_of_a_run_without_an_audit_node_is_an_error(
    muninn_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, schema in SCHEMAS.items():
        monkeypatch.setitem(RESULT_SCHEMAS, name, schema)
    store = LocalRunStore(muninn_home)
    create_project(store, tmp_path)
    flow = write_flow(tmp_path / "flow")
    started = runner.invoke(
        app,
        ["run", "start", "demo", "--flow", str(flow)],
        obj={"model_provider": provider_for(demo_model())},
    )
    [run] = store.list_runs()
    assert started.exit_code == 0, started.output
    destination = tmp_path / "exported"

    result = runner.invoke(
        app, ["run", "export", run.id, "--format", "audit", "--out", str(destination)]
    )

    assert result.exit_code == 1
    assert f"run {run.id} has no audit node" in result.output
    assert not destination.exists()


@needs_node
def test_export_audit_of_a_node_with_no_output_folder_is_an_error(
    audited: Audited, tmp_path: Path
) -> None:
    shutil.rmtree(audited.output_folder)
    destination = tmp_path / "exported"

    result = export_audit(audited, destination)

    assert result.exit_code == 1
    assert "has no output folder" in result.output
    assert not destination.exists()


def in_status(audited: Audited, status: NodeStatus) -> None:
    [node] = audited.store.list_node_runs(audited.run.id)
    audited.store.save_node_run(replace(node, status=status))


def assert_refused(result: Result, destination: Path) -> None:
    assert result.exit_code == 1, result.output
    assert "Traceback" not in result.output
    assert not destination.exists()


@needs_node
def test_export_audit_refuses_a_run_with_two_audit_nodes_and_names_them(
    audited: Audited, tmp_path: Path
) -> None:
    [first] = audited.store.list_node_runs(audited.run.id)
    audited.store.save_node_run(replace(first, node_id="second", position=1))
    destination = tmp_path / "exported"

    result = export_audit(audited, destination)

    assert_refused(result, destination)
    assert "2 audit nodes (audit, second)" in result.output
    assert "exports a run with one audit node" in " ".join(result.output.split())


@needs_node
def test_export_audit_refuses_a_failed_node_and_says_where_its_folder_is_kept(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    audited = run_audit_flow(server, muninn_home, tmp_path, {REPORT_NAME: REPORT})
    destination = tmp_path / "exported"

    result = export_audit(audited, destination)

    assert audited.run.status is RunStatus.FAILED
    assert_refused(result, destination)
    text = " ".join(result.output.split())
    assert "audit node audit of run" in text
    assert "failed" in text
    assert "kept in the run record" in text
    assert str(audited.output_folder) in text


@needs_node
def test_export_audit_refuses_a_node_that_is_still_running(
    audited: Audited, tmp_path: Path
) -> None:
    in_status(audited, NodeStatus.RUNNING)
    destination = tmp_path / "exported"

    result = export_audit(audited, destination)

    assert_refused(result, destination)
    assert "running" in result.output
    assert str(audited.output_folder) in " ".join(result.output.split())


@needs_node
@pytest.mark.parametrize("planted", ["file-link", "folder-link", "nested-link"])
def test_export_audit_refuses_an_output_folder_with_a_symbolic_link_and_copies_nothing(
    audited: Audited, tmp_path: Path, planted: str
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("TOP-SECRET", encoding="utf-8")
    folder = audited.output_folder
    if planted == "file-link":
        (folder / "leak.txt").symlink_to(outside / "secret.txt")
    elif planted == "folder-link":
        (folder / "leak-folder").symlink_to(outside, target_is_directory=True)
    else:
        (folder / "notes").mkdir()
        (folder / "notes" / "leak.txt").symlink_to(outside / "secret.txt")
    destination = tmp_path / "exported"

    result = export_audit(audited, destination)

    assert_refused(result, destination)
    expected = {
        "file-link": "leak.txt",
        "folder-link": "leak-folder",
        "nested-link": "notes/leak.txt",
    }
    assert f"'{expected[planted]}'" in result.output or expected[planted] in result.output
    assert "TOP-SECRET" not in result.output


@needs_node
def test_export_audit_writes_out_a_control_character_in_the_name_of_a_refused_entry(
    audited: Audited, tmp_path: Path
) -> None:
    (audited.output_folder / "bad\x1b[2Jname").symlink_to(tmp_path)
    destination = tmp_path / "exported"

    result = export_audit(audited, destination)

    assert_refused(result, destination)
    assert "\x1b" not in result.output
    assert "bad\\x1b[2Jname" in result.output


@needs_node
@pytest.mark.parametrize("existing", ["absent", "empty"])
def test_a_copy_that_fails_leaves_nothing_in_the_destination(
    audited: Audited, tmp_path: Path, existing: str
) -> None:
    unreadable = audited.output_folder / "run-metadata.json"
    unreadable.chmod(0)
    destination = tmp_path / "exported"
    if existing == "empty":
        destination.mkdir()
    try:
        result = export_audit(audited, destination)
    finally:
        unreadable.chmod(0o644)

    assert result.exit_code == 1, result.output
    assert destination.exists() is (existing == "empty")
    assert list(destination.rglob("*")) == []
    assert "Traceback" not in result.output
    text = " ".join(result.output.split())
    assert "cannot copy the output folder" in text
    assert f"nothing was left in {destination}" in text


@needs_node
def test_export_audit_prints_one_line_with_the_number_of_files_and_the_destination(
    audited: Audited, tmp_path: Path
) -> None:
    (audited.output_folder / "notes").mkdir()
    (audited.output_folder / "notes" / "extra.md").write_text("x", encoding="utf-8")
    destination = tmp_path / "exported"

    result = export_audit(audited, destination)

    assert result.exit_code == 0, result.output
    assert result.stdout == f"Exported 6 files to {destination}\n"


@needs_node
def test_export_audit_says_file_in_the_singular_for_one_file(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    audited = run_audit_flow(server, muninn_home, tmp_path)
    for path in audited.output_folder.iterdir():
        if path.name != REPORT_NAME:
            path.unlink()
    destination = tmp_path / "exported"

    result = export_audit(audited, destination)

    assert result.exit_code == 0, result.output
    assert result.stdout == f"Exported 1 file to {destination}\n"


@needs_node
def test_export_sarif_of_an_audit_only_run_names_the_audit_format(
    audited: Audited, tmp_path: Path
) -> None:
    sarif = tmp_path / "audit.sarif"

    result = runner.invoke(
        app, ["run", "export", audited.run.id, "--format", "sarif", "--out", str(sarif)]
    )

    assert result.exit_code == 1
    assert "--format audit" in " ".join(result.output.split())
    assert "Traceback" not in result.output
    assert not sarif.exists()


LONE_SURROGATE = "\ud800"


def refused_with_a_lone_surrogate(audited: Audited) -> None:
    run = audited.run
    assert run.status is RunStatus.FAILED
    assert "Traceback" not in audited.result.output
    [node] = audited.store.list_node_runs(run.id)
    assert node.error is not None
    assert "did not pass muninn's check" in node.error
    assert "\\ud800" in node.error
    assert LONE_SURROGATE not in node.error
    corrections = [
        item["content"]
        for seen in audited.server.requests
        for item in seen.payload["input"]
        if item.get("role") == "user" and "muninn checked the output folder" in item["content"]
    ]
    assert any("This is correction 2 of 2" in text for text in corrections)
    assert not [text for text in corrections if LONE_SURROGATE in text]


@needs_node
def test_a_confirmed_record_with_a_lone_surrogate_fingerprint_still_gets_its_corrections(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    metadata = {"run_status": "incomplete", "incomplete_reason": "no ledger was written"}
    files = {
        "run-metadata.json": json.dumps(metadata),
        "findings.json": json.dumps([confirmed_record(LONE_SURROGATE)]),
        REPORT_NAME: REPORT,
    }

    audited = run_audit_flow(server, muninn_home, tmp_path, files, agent_keeps_the_files=True)

    refused_with_a_lone_surrogate(audited)


@needs_node
def test_a_record_with_a_lone_surrogate_fingerprint_that_no_unit_lists_still_gets_its_corrections(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    files = agent_output_files({"run_status": "complete"}, REPORT)
    records = [*valid_records()[:2], needs_validation_record(LONE_SURROGATE)]
    files["findings.json"] = json.dumps(records)

    audited = run_audit_flow(server, muninn_home, tmp_path, files, agent_keeps_the_files=True)

    refused_with_a_lone_surrogate(audited)


def stored_flow(audited: Audited) -> Flow:
    return Flow.model_validate_json(audited.store.read_flow(audited.run.id))


def stored_hunting_minutes(audited: Audited) -> list[float | None]:
    return [
        node.hunting_minutes for node in stored_flow(audited).nodes if isinstance(node, AuditNode)
    ]


def main_instructions(server: FakeCodex, request: int = 0) -> str:
    return str(server.requests[request].payload["instructions"])


def hunting_lines(output: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith("Hunting time of audit node")]


@needs_node
def test_run_start_with_hunting_minutes_gives_the_run_that_limit(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    audited = run_audit_flow(
        server,
        muninn_home,
        tmp_path,
        options=("--hunting-minutes", "3"),
    )

    assert audited.result.exit_code == 0, audited.result.output
    assert stored_hunting_minutes(audited) == [3]
    assert "hunting time of 3 minutes" in main_instructions(server)
    assert hunting_lines(audited.show().output) == [
        "Hunting time of audit node audit: limit 3 minutes, not reached, "
        "0 units deferred, 0 hunters refused"
    ]


@needs_node
def test_run_start_with_hunting_minutes_zero_runs_the_audit_without_a_hunting_time(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    audited = run_audit_flow(
        server,
        muninn_home,
        tmp_path,
        options=("--hunting-minutes", "0"),
    )

    assert audited.result.exit_code == 0, audited.result.output
    assert stored_hunting_minutes(audited) == [None]
    assert "hunting time" not in main_instructions(server)
    saved = audited.store.read_node_result(audited.run.id, "audit")
    assert saved is not None
    assert AuditOutput.from_json(saved).hunting is None
    assert hunting_lines(audited.show().output) == []


@needs_node
def test_a_run_started_without_the_option_keeps_the_limit_of_the_flow_file(
    audited: Audited,
) -> None:
    assert stored_hunting_minutes(audited) == [10]
    assert "hunting time of 10 minutes" in main_instructions(audited.server)


@needs_node
def test_a_run_started_with_hunting_minutes_zero_and_stopped_on_the_budget_resumes_without_a_limit(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    stopped = run_audit_flow(
        server,
        muninn_home,
        tmp_path,
        options=("--hunting-minutes", "0", "--budget", "0.0000001"),
    )
    assert stopped.result.exit_code == 130, stopped.result.output
    assert stopped.run.status is RunStatus.STOPPED
    assert stored_hunting_minutes(stopped) == [None]
    calls = len(server.requests)

    resumed = runner.invoke(
        app,
        ["run", "resume", stopped.run.id],
        obj={"model_provider": CodexProvider(muninn_home, server.client(), server.token_url)},
    )

    assert resumed.exit_code == 0, resumed.output
    assert len(server.requests) > calls
    assert stopped.store.get_run(stopped.run.id).status is RunStatus.SUCCEEDED
    assert stored_hunting_minutes(stopped) == [None]
    after = [str(seen.payload["instructions"]) for seen in server.requests[calls:]]
    main = [text for text in after if not text.startswith("You are a research sub-agent")]
    assert main
    assert all("hunting time" not in text for text in main)
    assert hunting_lines(runner.invoke(app, ["run", "show", stopped.run.id]).output) == []


@needs_node
def test_run_rerun_with_hunting_minutes_zero_takes_the_limit_off_the_new_run(
    audited: Audited, muninn_home: Path
) -> None:
    server = audited.server
    calls = len(server.requests)

    rerun = runner.invoke(
        app,
        ["run", "rerun", audited.run.id, "--from", "audit", "--hunting-minutes", "0"],
        obj={"model_provider": CodexProvider(muninn_home, server.client(), server.token_url)},
    )

    assert rerun.exit_code == 0, rerun.output
    match = re.search(r"Run (\d{8}-\d{6}-[0-9a-f]{4}):", rerun.output)
    assert match, rerun.output
    new = Audited(server, audited.store, rerun, audited.store.get_run(match.group(1)))
    assert new.run.id != audited.run.id
    assert stored_hunting_minutes(new) == [None]
    assert stored_hunting_minutes(audited) == [10]
    assert "hunting time" not in main_instructions(server, calls)
    assert hunting_lines(new.show().output) == []


TWO_AUDITS = """\
name: audit
model: codex:gpt-6-luna
nodes:
  - id: first
    kind: audit
    model: codex:gpt-6-luna
    skill: security-audit
    task: task.md
    bookkeeping: {first}
  - id: second
    kind: audit
    model: codex:gpt-6-luna
    skill: security-audit
    task: task.md
    bookkeeping: muninn
    hunting_minutes: 10
"""


def two_audits_flow(directory: Path, first: str) -> Path:
    directory.mkdir()
    (directory / "task.md").write_text("Audit the code and write every file.\n", encoding="utf-8")
    path = directory / "flow.yaml"
    path.write_text(TWO_AUDITS.format(first=first), encoding="utf-8")
    return path


def rerun_of(server: FakeCodex, muninn_home: Path, source: str, *options: str) -> Result:
    return runner.invoke(
        app,
        ["run", "rerun", source, *options],
        obj={"model_provider": CodexProvider(muninn_home, server.client(), server.token_url)},
    )


def source_run_of_two_audits(server: FakeCodex, muninn_home: Path, tmp_path: Path) -> Audited:
    store = LocalRunStore(muninn_home)
    create_project(store, tmp_path)
    server.script = auditor(output_files({"run_status": "complete"}, REPORT))
    flow = str(two_audits_flow(tmp_path / "source-flow", "muninn"))
    result = runner.invoke(
        app,
        ["run", "start", "demo", "--flow", flow],
        obj={"model_provider": CodexProvider(muninn_home, server.client(), server.token_url)},
    )
    assert result.exit_code == 0, result.output
    match = re.search(r"Run (\d{8}-\d{6}-[0-9a-f]{4}):", result.output)
    assert match, result.output
    return Audited(server, store, result, store.get_run(match.group(1)))


@needs_node
def test_run_rerun_with_hunting_minutes_reaches_only_the_audit_nodes_from_the_node_on(
    server: FakeCodex, muninn_home: Path, tmp_path: Path
) -> None:
    source = source_run_of_two_audits(server, muninn_home, tmp_path)
    flow = str(two_audits_flow(tmp_path / "rerun-flow", "agent"))

    rerun = rerun_of(
        server,
        muninn_home,
        source.run.id,
        "--from",
        "second",
        "--flow",
        flow,
        "--hunting-minutes",
        "5",
    )

    assert rerun.exit_code == 0, rerun.output
    [new] = [run for run in source.store.list_runs() if run.id != source.run.id]
    stored = Flow.model_validate_json(source.store.read_flow(new.id))
    was = stored_flow(source)
    assert stored.nodes[0] == was.nodes[0]
    assert [node.hunting_minutes for node in stored.nodes if isinstance(node, AuditNode)] == [
        None,
        5,
    ]


AUDIT_THEN_AGENT = """\
name: audit
model: codex:gpt-6-luna
nodes:
  - id: audit
    kind: audit
    model: codex:gpt-6-luna
    skill: security-audit
    task: task.md
    bookkeeping: muninn
  - id: findings
    kind: agent
    prompt: findings.md
    output: findings
"""


def audit_then_agent_flow(directory: Path) -> Path:
    directory.mkdir()
    (directory / "task.md").write_text("Audit the code and write every file.\n", encoding="utf-8")
    (directory / "findings.md").write_text("List the findings.\n", encoding="utf-8")
    path = directory / "flow.yaml"
    path.write_text(AUDIT_THEN_AGENT, encoding="utf-8")
    return path


@needs_node
def test_run_rerun_with_hunting_minutes_from_a_node_after_the_last_audit_node_is_refused(
    audited: Audited, muninn_home: Path, tmp_path: Path
) -> None:
    flow = str(audit_then_agent_flow(tmp_path / "rerun-flow"))
    calls = len(audited.server.requests)

    rerun = rerun_of(
        audited.server,
        muninn_home,
        audited.run.id,
        "--from",
        "findings",
        "--flow",
        flow,
        "--hunting-minutes",
        "5",
    )

    assert rerun.exit_code == 1
    assert (
        "error: --hunting-minutes needs an audit node from 'findings' on, and flow 'audit' "
        "has none" in rerun.output
    )
    assert [run.id for run in audited.store.list_runs()] == [audited.run.id]
    assert len(audited.server.requests) == calls


@needs_node
def test_run_rerun_with_hunting_minutes_from_a_node_that_is_not_in_the_flow_says_so_as_without_it(
    audited: Audited, muninn_home: Path
) -> None:
    options = ("--from", "nope", "--hunting-minutes", "5")

    refused = rerun_of(audited.server, muninn_home, audited.run.id, *options)
    plain = rerun_of(audited.server, muninn_home, audited.run.id, "--from", "nope")

    assert refused.exit_code == plain.exit_code == 1
    assert "error: flow 'audit' has no node 'nope'; nodes: audit" in refused.output
    assert "--hunting-minutes needs" not in refused.output
    assert [run.id for run in audited.store.list_runs()] == [audited.run.id]


def test_run_start_with_hunting_minutes_for_a_flow_without_an_audit_node_is_refused(
    muninn_home: Path, tmp_path: Path
) -> None:
    store = LocalRunStore(muninn_home)
    create_project(store, tmp_path)

    result = runner.invoke(
        app, ["run", "start", "demo", "--flow", "detect", "--hunting-minutes", "5"]
    )

    assert result.exit_code == 1
    assert (
        "error: --hunting-minutes needs an audit node, and flow 'detect' has none" in result.output
    )
    assert store.list_runs() == []


@pytest.mark.parametrize("value", ["-1", "nan", "inf"])
def test_run_start_with_a_hunting_minutes_value_that_is_no_limit_is_refused(
    muninn_home: Path, tmp_path: Path, value: str
) -> None:
    store = LocalRunStore(muninn_home)
    create_project(store, tmp_path)

    result = runner.invoke(
        app, ["run", "start", "demo", "--flow", "audit", f"--hunting-minutes={value}"]
    )

    assert result.exit_code == 1
    assert (
        "error: --hunting-minutes must be 0 or a number of minutes above 0, not " in result.output
    )
    assert store.list_runs() == []


@pytest.mark.parametrize("command", ["start", "rerun"])
def test_run_start_and_run_rerun_show_the_hunting_minutes_option_in_their_help(
    command: str,
) -> None:
    result = runner.invoke(app, ["run", command, "--help"])

    assert result.exit_code == 0
    text = " ".join(re.sub("[│╭╮╰╯─]", " ", result.output).split())
    assert "--hunting-minutes MINUTES" in text
    assert (
        "Minutes from the start of an audit node after which no new analysis starts. Coverage "
        "units that are not analysed by then are deferred, and the result says so. 0 turns the "
        "limit off. Default: the flow file's value."
    ) in text


@pytest.mark.parametrize("command", ["scan", "rerun"])
def test_bench_scan_and_bench_rerun_have_no_hunting_minutes_option(command: str) -> None:
    result = runner.invoke(app, ["bench", command, "--help"])

    assert result.exit_code == 0
    assert "--hunting-minutes" not in result.output
