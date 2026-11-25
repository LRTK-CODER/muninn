import json
import re
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.messages import BaseMessage
from typer.testing import CliRunner, Result

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import FakeProvider, ScriptedChatModel, provider_for, text
from muninn.adapters import prices
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.flow import Flow, flow_digest, load_flow
from muninn.core.models import Billing, NodeStatus, RunStatus
from muninn.core.results import RESULT_SCHEMAS
from muninn.flow.ports import ChatModel
from sarif_schema import schema_errors

runner = CliRunner()


@pytest.fixture(autouse=True)
def _demo_schemas(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, schema in SCHEMAS.items():
        monkeypatch.setitem(RESULT_SCHEMAS, name, schema)


@pytest.fixture
def store(muninn_home: Path, tmp_path: Path) -> LocalRunStore:
    store = LocalRunStore(muninn_home)
    create_project(store, tmp_path)
    return store


@pytest.fixture
def flow(tmp_path: Path) -> Path:
    return write_flow(tmp_path / "flow")


@pytest.fixture
def model() -> ScriptedChatModel:
    return demo_model()


def run_id_in(result: Result) -> str:
    match = re.search(r"Run (\d{8}-\d{6}-[0-9a-f]{4}):", result.output)
    assert match, result.output
    return match.group(1)


def start(flow: Path, model: ScriptedChatModel) -> Result:
    return runner.invoke(
        app,
        ["run", "start", "demo", "--flow", str(flow)],
        obj={"model_provider": provider_for(model)},
    )


def test_start_tells_a_logged_out_user_to_log_in(store: LocalRunStore, flow: Path) -> None:
    result = runner.invoke(app, ["run", "start", "demo", "--flow", str(flow)])

    assert result.exit_code == 1
    assert "error: not logged in to Codex; run `muninn auth login codex` first" in result.output
    assert store.list_runs() == []


def test_start_tells_a_user_without_an_api_key_which_variable_to_set(
    store: LocalRunStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    flow = write_flow(tmp_path / "anthropic-flow", "anthropic:claude-sonnet-5-5")

    result = runner.invoke(app, ["run", "start", "demo", "--flow", str(flow)])

    assert result.exit_code == 1
    assert "ANTHROPIC_API_KEY" in result.output
    assert store.list_runs() == []


def test_a_run_on_an_api_model_is_billed_as_api(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    provider = FakeProvider(ChatModel(model=model, billing=Billing.API))

    result = runner.invoke(
        app, ["run", "start", "demo", "--flow", str(flow)], obj={"model_provider": provider}
    )

    assert result.exit_code == 0, result.output
    assert "Cost: $0.0007 (api)." in " ".join(result.output.split())
    [run] = store.list_runs()
    assert {node.billing for node in store.list_node_runs(run.id)} == {Billing.API}


def test_start_runs_the_flow_and_prints_the_nodes(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    result = start(flow, model)

    assert result.exit_code == 0, result.output
    assert f"Run {run_id_in(result)}: succeeded" in result.output
    for node in ("list", "auth", "report"):
        assert node in result.output
    assert "Total tokens in/out: 621/54. Cost: $0.0007 (subscription, API list price)." in " ".join(
        result.output.split()
    )
    [run] = store.list_runs()
    assert run.status is RunStatus.SUCCEEDED


def test_start_reports_a_bad_flow_or_project_before_calling_a_model(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel, tmp_path: Path
) -> None:
    flow.write_text("name: demo\nnodes: []\n", encoding="utf-8")

    bad_flow = start(flow, model)
    missing = runner.invoke(
        app,
        ["run", "start", "nope", "--flow", str(flow)],
        obj={"model_provider": provider_for(model)},
    )

    assert bad_flow.exit_code == 1
    assert "invalid flow" in bad_flow.output
    assert missing.exit_code == 1
    assert "project 'nope' does not exist" in missing.output
    assert model.calls == []
    assert store.list_runs() == []


def test_a_failed_run_exits_one_and_resume_finishes_it(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    model.failing.add("AUTH")
    failed = start(flow, model)
    run_id = run_id_in(failed)

    assert failed.exit_code == 1
    assert "Stopped because: node auth failed" in failed.output
    assert f"Resume with: muninn run resume {run_id}" in failed.output

    model.failing.clear()
    model.calls.clear()
    resumed = runner.invoke(
        app, ["run", "resume", run_id], obj={"model_provider": provider_for(model)}
    )

    assert resumed.exit_code == 0, resumed.output
    assert f"Run {run_id}: succeeded" in resumed.output
    assert set(model.calls) == {"AUTH", "REPORT"}
    assert all(n.status is NodeStatus.SUCCEEDED for n in store.list_node_runs(run_id))


def test_a_usage_limit_stops_the_run_with_exit_130_and_resume_finishes_it(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    model.limited.add("AUTH")
    stopped = start(flow, model)
    run_id = run_id_in(stopped)

    assert stopped.exit_code == 130
    assert f"Run {run_id}: stopped" in stopped.output
    assert "Stopped because: usage limit reached for AUTH" in stopped.output
    assert f"Resume with: muninn run resume {run_id}" in stopped.output

    logged_out = runner.invoke(app, ["run", "resume", run_id])
    assert logged_out.exit_code == 1
    assert "muninn auth login codex" in logged_out.output

    model.limited.clear()
    resumed = runner.invoke(
        app, ["run", "resume", run_id], obj={"model_provider": provider_for(model)}
    )

    assert resumed.exit_code == 0, resumed.output
    assert f"Run {run_id}: succeeded" in resumed.output


def test_resume_refuses_a_finished_run_and_an_unknown_run(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    run_id = run_id_in(start(flow, model))
    obj = {"model_provider": provider_for(model)}

    finished = runner.invoke(app, ["run", "resume", run_id], obj=obj)
    unknown = runner.invoke(app, ["run", "resume", "20260101-000000-abcd"], obj=obj)

    assert finished.exit_code == 1
    assert "nothing to resume" in finished.output
    assert unknown.exit_code == 1
    assert "does not exist" in unknown.output


def rerun(run_id: str, model: ScriptedChatModel, *args: str) -> Result:
    return runner.invoke(
        app,
        ["run", "rerun", run_id, *args],
        obj={"model_provider": provider_for(model)},
    )


def test_rerun_starts_a_new_run_from_one_node_with_the_changed_prompt(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    source = run_id_in(start(flow, model))
    model.calls.clear()
    (flow.parent / "prompts" / "report.md").write_text("REPORT2", encoding="utf-8")

    result = rerun(source, model, "--from", "report", "--flow", str(flow))

    assert result.exit_code == 0, result.output
    assert f"Rerunning run {source} from node report." in result.output
    new = run_id_in(result)
    assert new != source
    assert set(model.calls) == {"REPORT2"}
    assert store.get_run(new).note == f"rerun of {source} from report"


FINDINGS_FLOW = """\
name: repeating
model: codex:scripted
nodes:
  - id: vulnerabilities
    kind: agent
    prompt: prompts/vulnerabilities.md
    output: findings
REPEAT"""


def findings_flow(directory: Path, repeat: int) -> Path:
    (directory / "prompts").mkdir(parents=True, exist_ok=True)
    (directory / "prompts" / "vulnerabilities.md").write_text("VULNERABILITIES", encoding="utf-8")
    path = directory / "flow.yaml"
    path.write_text(
        FINDINGS_FLOW.replace("REPEAT", f"    repeat: {repeat}\n" if repeat > 1 else ""),
        encoding="utf-8",
    )
    return path


def findings_model() -> ScriptedChatModel:
    return ScriptedChatModel(
        respond=lambda messages: text("Looked."), answer=lambda messages: {"findings": []}
    )


def test_rerun_says_which_node_fields_differ_from_the_flow_of_the_run(
    store: LocalRunStore, tmp_path: Path
) -> None:
    model = findings_model()
    one_pass = findings_flow(tmp_path / "one", 1)
    two_passes = findings_flow(tmp_path / "two", 2)
    source = run_id_in(start(one_pass, model))
    model.calls.clear()

    result = rerun(source, model, "--from", "vulnerabilities", "--flow", str(two_passes))

    assert result.exit_code == 0, result.output
    assert "vulnerabilities: repeat 1 -> 2" in result.output
    assert "VULNERABILITIES" not in result.output


def start_repeating(flow: Path, model: ScriptedChatModel, *args: str) -> Result:
    return runner.invoke(
        app,
        ["run", "start", "demo", "--flow", str(flow), *args],
        obj={"model_provider": provider_for(model)},
    )


def passes(model: ScriptedChatModel) -> int:
    return model.calls.count("VULNERABILITIES") // 2


def stored_repeats(store: LocalRunStore, result: Result) -> list[int]:
    return [
        node.repeat
        for node in Flow.model_validate_json(store.read_flow(run_id_in(result))).agent_nodes
    ]


def test_start_with_repeat_runs_and_stores_the_findings_node_that_many_times(
    store: LocalRunStore, tmp_path: Path
) -> None:
    model = findings_model()

    result = start_repeating(findings_flow(tmp_path / "f", 1), model, "--repeat", "3")

    assert result.exit_code == 0, result.output
    assert passes(model) == 3
    assert stored_repeats(store, result) == [3]


def test_start_with_repeat_one_runs_a_single_pass_of_a_two_pass_flow(
    store: LocalRunStore, tmp_path: Path
) -> None:
    model = findings_model()

    result = start_repeating(findings_flow(tmp_path / "f", 2), model, "--repeat", "1")

    assert result.exit_code == 0, result.output
    assert passes(model) == 1
    assert stored_repeats(store, result) == [1]


def test_start_without_repeat_keeps_the_flow_file_and_its_hash(
    store: LocalRunStore, tmp_path: Path
) -> None:
    flow = findings_flow(tmp_path / "f", 2)
    loaded = load_flow(flow)

    result = start_repeating(flow, findings_model())

    assert store.get_run(run_id_in(result)).flow_sha256 == flow_digest(loaded)
    assert stored_repeats(store, result) == [2]


def test_the_hash_of_a_run_follows_the_chosen_repeat(store: LocalRunStore, tmp_path: Path) -> None:
    flow = findings_flow(tmp_path / "f", 2)
    default = start_repeating(flow, findings_model())
    chosen = start_repeating(flow, findings_model(), "--repeat", "3")

    digest = store.get_run(run_id_in(chosen)).flow_sha256

    assert digest == flow_digest(load_flow(flow, repeat=3))
    assert digest != store.get_run(run_id_in(default)).flow_sha256


@pytest.mark.parametrize("value", ["0", "6", "-1"])
def test_start_rejects_a_repeat_outside_one_to_five(
    store: LocalRunStore, tmp_path: Path, value: str
) -> None:
    model = findings_model()

    result = start_repeating(findings_flow(tmp_path / "f", 1), model, "--repeat", value)

    assert result.exit_code == 1
    assert f"error: --repeat must be from 1 to 5, not {value}" in result.output
    assert model.calls == []


def test_start_rejects_a_repeat_for_a_flow_without_a_mergeable_node(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    result = start_repeating(flow, model, "--repeat", "2")

    assert result.exit_code == 1
    assert "error: --repeat needs a node whose results can be merged across passes" in result.output
    assert model.calls == []


def test_rerun_with_repeat_records_the_chosen_value_for_the_rerun_node(
    store: LocalRunStore, tmp_path: Path
) -> None:
    model = findings_model()
    flow = findings_flow(tmp_path / "f", 1)
    source = run_id_in(start(flow, model))
    model.calls.clear()

    result = rerun(source, model, "--from", "vulnerabilities", "--flow", str(flow), "--repeat", "2")

    assert result.exit_code == 0, result.output
    assert passes(model) == 2
    assert stored_repeats(store, result) == [2]


def test_rerun_keeps_the_earlier_nodes_of_the_run_and_resumes_with_them(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    source = run_id_in(start(flow, model))
    (flow.parent / "prompts" / "report.md").write_text("REPORT2", encoding="utf-8")
    flow.write_text(
        flow.read_text(encoding="utf-8").replace(
            "tools: [list_files, read_file]", "tools: [list_files, read_file, grep]"
        ),
        encoding="utf-8",
    )
    model.failing.add("REPORT2")

    failed = rerun(source, model, "--from", "report", "--flow", str(flow))

    assert failed.exit_code == 1
    assert "differs from the flow run" in failed.output
    assert failed.output.index("report: prompt changed") < failed.output.index("Not applied")
    assert "list: tools list_files, read_file -> list_files, read_file, grep" in failed.output
    new = run_id_in(failed)
    model.failing.clear()
    model.calls.clear()

    resumed = runner.invoke(
        app, ["run", "resume", new], obj={"model_provider": provider_for(model)}
    )

    assert resumed.exit_code == 0, resumed.output
    assert set(model.calls) == {"REPORT2"}
    kept = Flow.model_validate_json(store.read_flow(new))
    assert kept.agent_nodes[0].tools == ["list_files", "read_file"]


def test_rerun_with_the_same_flow_says_nothing_about_differences(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    source = run_id_in(start(flow, model))

    result = rerun(source, model, "--from", "report", "--flow", str(flow))

    assert result.exit_code == 0, result.output
    assert "differs" not in result.output


def test_rerun_says_when_the_stored_flow_of_the_run_cannot_be_compared(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    source = run_id_in(start(flow, model))
    store.write_flow(source, "not json")
    (flow.parent / "prompts" / "report.md").write_text("REPORT2", encoding="utf-8")

    result = rerun(source, model, "--from", "report", "--flow", str(flow))

    assert "cannot be compared" in result.output
    assert "hash differs" in result.output


def test_rerun_without_a_flow_uses_the_bundled_flow_the_run_was_started_with(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = run_id_in(start(flow, model))
    model.calls.clear()
    asked: list[str] = []

    def resolve(reference: str) -> Path:
        asked.append(reference)
        return flow

    monkeypatch.setattr("muninn.cli.run.resolve_flow", resolve)

    result = rerun(source, model, "--from", "report")

    assert result.exit_code == 0, result.output
    assert asked == ["demo"]


def test_rerun_reports_a_bad_request_before_calling_a_model(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    source = run_id_in(start(flow, model))
    model.calls.clear()

    unknown_node = rerun(source, model, "--from", "nope", "--flow", str(flow))
    unknown_run = rerun("20260101-000000-abcd", model, "--from", "report", "--flow", str(flow))
    unknown_flow = rerun(source, model, "--from", "report")

    assert unknown_node.exit_code == 1
    assert "no node 'nope'" in unknown_node.output
    assert unknown_run.exit_code == 1
    assert "does not exist" in unknown_run.output
    assert unknown_flow.exit_code == 1
    assert "not a flow file or a bundled flow" in unknown_flow.output
    assert model.calls == []
    assert [run.id for run in store.list_runs()] == [source]


def test_a_failed_rerun_exits_one_and_resume_finishes_it(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    source = run_id_in(start(flow, model))
    model.failing.add("AUTH")

    failed = rerun(source, model, "--from", "auth", "--flow", str(flow))
    new = run_id_in(failed)

    assert failed.exit_code == 1
    assert f"Resume with: muninn run resume {new}" in failed.output
    model.failing.clear()
    resumed = runner.invoke(
        app, ["run", "resume", new], obj={"model_provider": provider_for(model)}
    )
    assert resumed.exit_code == 0, resumed.output
    assert store.get_run(new).status is RunStatus.SUCCEEDED


def test_run_list_and_show_read_the_run_record(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    assert runner.invoke(app, ["run", "list"]).output.strip() == "No runs."
    run_id = run_id_in(start(flow, model))

    listed = runner.invoke(app, ["run", "list", "demo"])
    shown = runner.invoke(app, ["run", "show", run_id])
    unknown = runner.invoke(app, ["run", "show", "20260101-000000-abcd"])

    assert listed.exit_code == 0
    assert run_id in listed.output
    assert "succeeded" in listed.output
    assert shown.exit_code == 0
    assert f"Run {run_id}: succeeded" in shown.output
    assert "Project demo, flow demo" in shown.output
    assert unknown.exit_code == 1


def finding(**changes: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "title": "SQL injection in order search",
        "kind": "sql_injection",
        "cwe": 89,
        "location": {"file": "shop/orders.py", "line": 41},
        "endpoint": {"method": "GET", "path": "/orders/search"},
        "reason": "The q query parameter is joined into the SQL string and run without escaping.",
        "evidence": [],
    }
    return {**entry, **changes}


def show_with_findings(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel, entries: list[dict[str, Any]]
) -> str:
    run_id = run_id_in(start(flow, model))
    store.write_node_result(run_id, "report", {"schema": "findings/1", "findings": entries})
    return runner.invoke(app, ["run", "show", run_id]).output


def test_run_show_lists_the_findings_of_a_run(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    output = show_with_findings(
        store,
        flow,
        model,
        [
            finding(),
            finding(
                title="Hard-coded signing key",
                kind="hardcoded_secret",
                cwe=798,
                location={"file": "config.py", "line": 3},
                endpoint=None,
                reason="The JWT secret is a string literal.",
            ),
        ],
    )

    assert output.rstrip().endswith(
        "\n\nFindings: 1\n"
        "1. SQL injection in order search (CWE-89, sql_injection)\n"
        "   shop/orders.py:41  GET /orders/search\n"
        "   The q query parameter is joined into the SQL string and run without escaping.\n"
        "\n"
        "Hardening: 1\n"
        "2. Hard-coded signing key (CWE-798, hardcoded_secret)\n"
        "   config.py:3\n"
        "   The JWT secret is a string literal."
    )


def test_run_show_says_when_a_run_found_nothing(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    output = show_with_findings(store, flow, model, [])

    assert output.rstrip().endswith("\n\nFindings: 0\n\nHardening: 0")


def test_run_show_keeps_the_stored_number_of_each_finding_in_its_own_part(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    secret = finding(title="Hard-coded key", kind="hardcoded_secret", cwe=798, endpoint=None)
    output = show_with_findings(
        store,
        flow,
        model,
        [
            finding(title="First"),
            secret | {"title": "Second"},
            finding(title="Third", cwe=78, kind="command_injection"),
            secret | {"title": "Fourth"},
        ],
    )

    findings_part, hardening_part = output.split("Hardening: ")
    assert "Findings: 2" in findings_part
    assert re.findall(r"^(\d+)\. (.+?) \(", findings_part, re.M) == [
        ("1", "First"),
        ("3", "Third"),
    ]
    assert hardening_part.startswith("2\n")
    assert re.findall(r"^(\d+)\. (.+?) \(", hardening_part, re.M) == [
        ("2", "Second"),
        ("4", "Fourth"),
    ]


def test_run_show_of_only_hardening_entries_prints_findings_as_zero(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    output = show_with_findings(store, flow, model, [finding(cwe=798, endpoint=None)])

    assert "\n\nFindings: 0\n\nHardening: 1\n1. SQL injection in order search (CWE-798" in output


def test_run_show_of_only_findings_prints_hardening_as_zero(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    output = show_with_findings(store, flow, model, [finding()])

    assert output.rstrip().endswith("\n\nHardening: 0")
    assert "\n\nFindings: 1\n1. SQL injection in order search" in output


def test_run_show_without_a_findings_result_prints_no_findings_block(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    run_id = run_id_in(start(flow, model))

    output = runner.invoke(app, ["run", "show", run_id]).output
    assert "Findings" not in output
    assert "Hardening" not in output


def test_node_show_prints_the_result_and_the_conversation(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    run_id = run_id_in(start(flow, model))

    shown = runner.invoke(app, ["node", "show", run_id, "list"])
    missing = runner.invoke(app, ["node", "show", run_id, "nope"])

    assert shown.exit_code == 0, shown.output
    assert "Node list of run" in shown.output
    assert "codex:scripted, subscription" in shown.output
    assert '"schema": "files/1"' in shown.output
    assert "[system] LIST" in shown.output
    assert '  call list_files({"path": "."})' in shown.output
    assert "[tool] README.md\napi_views/" in shown.output
    assert missing.exit_code == 1
    assert "has no node 'nope'; nodes: list, auth, report" in missing.output


def test_node_show_writes_out_the_control_characters_of_a_conversation(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    run_id = run_id_in(start(flow, model))
    store.append_message(run_id, "list", {"role": "tool", "content": "line one\n\x9b2Jhidden\ttab"})

    shown = runner.invoke(app, ["node", "show", run_id, "list"])

    assert shown.exit_code == 0, shown.output
    assert "\x9b" not in shown.output
    assert "[tool] line one\n\\x9b2Jhidden\ttab" in shown.output


def test_node_show_of_a_failed_node_shows_the_error(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    model.failing.add("AUTH")
    run_id = run_id_in(start(flow, model))

    shown = runner.invoke(app, ["node", "show", run_id, "auth"])

    assert "auth of run" in shown.output
    assert "failed" in shown.output
    assert "Error: model unavailable for AUTH" in shown.output
    assert "(none)" in shown.output


def test_checkpoints_live_in_the_same_database_as_the_run_record(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel, muninn_home: Path
) -> None:
    start(flow, model)

    with closing(sqlite3.connect(muninn_home / "muninn.db")) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    assert {"runs", "node_runs", "checkpoints", "writes"} <= tables


def test_progress_goes_to_stderr_and_the_summary_stays_on_stdout(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    model.failing.add("AUTH")

    failed = start(flow, model)
    run_id = run_id_in(failed)
    model.failing.clear()
    resumed = runner.invoke(
        app, ["run", "resume", run_id], obj={"model_provider": provider_for(model)}
    )

    assert failed.stderr.splitlines()[:4] == [
        "[1/3] list started",
        "[1/3] list succeeded  0s  2 tool calls  tokens 307/28",
        "[2/3] auth started",
        "[2/3] auth failed  0s  0 tool calls  tokens 0/0  error: model unavailable for AUTH",
    ]
    assert "[1/3]" not in failed.stdout
    assert f"Run {run_id}: failed" in failed.stdout
    assert [line.split("  ")[0] for line in resumed.stderr.splitlines()] == [
        "[2/3] auth started",
        "[2/3] auth succeeded",
        "[3/3] report started",
        "[3/3] report succeeded",
    ]
    assert f"Run {run_id}: succeeded" in resumed.stdout


def test_a_priced_model_shows_the_cost_with_its_billing_in_run_and_node_views(
    store: LocalRunStore, model: ScriptedChatModel, tmp_path: Path
) -> None:
    priced = write_flow(tmp_path / "priced", "codex:gpt-5.6-sol")

    started = start(priced, model)
    run_id = run_id_in(started)
    shown = runner.invoke(app, ["run", "show", run_id])
    node = runner.invoke(app, ["node", "show", run_id, "list"])

    assert "Cost: $0.0036 (subscription, API list price)." in " ".join(started.output.split())
    assert "Cost: $0.0036 (subscription, API list price)." in " ".join(shown.output.split())
    assert "tokens 307/28, $0.0018, 2 tool calls" in node.output
    assert "gpt-5.6-sol, subscription" in node.output


def test_start_refuses_a_model_without_a_price_and_records_no_run(
    store: LocalRunStore, model: ScriptedChatModel, tmp_path: Path
) -> None:
    unpriced = write_flow(tmp_path / "unpriced", "codex:no-such-model")

    result = start(unpriced, model)

    assert result.exit_code == 1
    assert (
        "error: node list uses codex:no-such-model, which has no price in the model price data. "
        "muninn only runs models with a known price."
    ) in " ".join(result.output.split())
    assert model.calls == []
    assert store.list_runs() == []


def test_resume_refuses_a_model_whose_price_is_gone_and_leaves_the_run_as_it_was(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel, muninn_home: Path
) -> None:
    model.failing.add("AUTH")
    run_id = run_id_in(start(flow, model))
    model.failing.clear()
    model.calls.clear()
    (muninn_home / "prices" / "litellm.json").write_text(
        json.dumps({"gpt-5.6-sol": {"input_cost_per_token": 4e-6, "output_cost_per_token": 2e-5}}),
        encoding="utf-8",
    )

    result = runner.invoke(
        app, ["run", "resume", run_id], obj={"model_provider": provider_for(model)}
    )

    assert result.exit_code == 1
    assert "node auth uses codex:scripted, which has no price" in " ".join(result.output.split())
    assert model.calls == []
    assert store.get_run(run_id).status is RunStatus.FAILED


def test_without_a_price_file_every_run_is_refused_after_a_warning(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    def offline() -> str:
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(prices, "fetch_litellm_prices", offline)

    result = start(flow, model)

    assert result.exit_code == 1
    output = " ".join(result.output.split())
    assert (
        "warning: could not fetch model prices (offline); no model can run without prices" in output
    )
    assert "error: node list uses codex:scripted, which has no price" in output
    assert model.calls == []
    assert store.list_runs() == []


def test_issues_left_after_review_show_in_progress_run_show_and_node_show(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    demo_answer = model.answer

    def answer(messages: Sequence[BaseMessage]) -> dict[str, Any]:
        found = demo_answer(messages)
        if messages[0].text == "AUTH":
            found["endpoints"][0]["evidence"].append({"file": "api_views/users.py", "line": 99})
        return found

    model.answer = answer

    started = start(flow, model)
    run_id = run_id_in(started)
    shown = runner.invoke(app, ["run", "show", run_id])
    node = runner.invoke(app, ["node", "show", run_id, "auth"])

    assert started.exit_code == 0, started.output
    assert "[2/3] auth succeeded  0s  1 tool call  tokens 221/24  1 issue left" in started.stderr
    assert "[1/3] list succeeded  0s  2 tool calls  tokens 307/28\n" in started.stderr
    cells = [
        [cell.strip() for cell in re.split("[│┃]", line)[1:-1]]
        for line in shown.output.splitlines()
        if re.match("[│┃]", line)
    ]
    issues = {row[0]: row[-1] for row in cells}
    assert issues == {"Node": "Issues", "list": "0", "auth": "1", "report": "0"}
    assert "Issues left after review:" in node.output
    assert "- endpoints[0].evidence[1]: line 99 is past the end of api_views/users.py" in (
        node.output
    )


def test_node_show_writes_out_a_control_character_of_an_issue_left_after_review(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    demo_answer = model.answer

    def answer(messages: Sequence[BaseMessage]) -> dict[str, Any]:
        found = demo_answer(messages)
        if messages[0].text == "AUTH":
            found["endpoints"][0]["evidence"].append({"file": "api\x07\u202eviews.py", "line": 99})
        return found

    model.answer = answer
    (store.source_dir("demo") / "api\x07\u202eviews.py").write_text("one\n", encoding="utf-8")

    run_id = run_id_in(start(flow, model))
    node = runner.invoke(app, ["node", "show", run_id, "auth"])

    assert "Issues left after review:" in node.output
    assert "\x07" not in node.output
    assert "\u202e" not in node.output
    assert "api\\x07\\u202eviews.py" in node.output


def test_rerun_with_a_label_uses_it_as_the_note_of_the_new_run(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    source = run_id_in(start(flow, model))

    result = rerun(source, model, "--from", "report", "--flow", str(flow), "--label", "prompt-b")

    assert result.exit_code == 0, result.output
    assert store.get_run(run_id_in(result)).note == "prompt-b"


def export_run(
    store: LocalRunStore,
    flow: Path,
    model: ScriptedChatModel,
    entries: list[dict[str, Any]],
    *args: str,
) -> Result:
    run_id = run_id_in(start(flow, model))
    store.write_node_result(run_id, "report", {"schema": "findings/1", "findings": entries})
    return runner.invoke(app, ["run", "export", run_id, "--format", "sarif", *args])


def exported_results(result: Result) -> list[dict[str, Any]]:
    assert result.exit_code == 0, result.output
    return list(json.loads(result.stdout)["runs"][0]["results"])


def test_export_writes_a_schema_valid_sarif_log_with_one_result_per_finding(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    config = finding(
        title="Hard-coded signing key",
        kind="hardcoded_secret",
        cwe=798,
        location={"file": "config.py", "line": 3},
        endpoint=None,
        reason="The JWT secret is a string literal.",
    )

    result = export_run(store, flow, model, [finding(), config])

    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert schema_errors(document) == []
    assert document["version"] == "2.1.0"
    driver = document["runs"][0]["tool"]["driver"]
    assert driver["name"] == "muninn"
    results = document["runs"][0]["results"]
    assert [
        (r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"], r["ruleId"])
        for r in results
    ] == [("shop/orders.py", "sql_injection"), ("config.py", "hardcoded_secret")]
    assert [r["locations"][0]["physicalLocation"]["region"]["startLine"] for r in results] == [
        41,
        3,
    ]
    assert results[0]["message"]["text"] == (
        "SQL injection in order search\n\n"
        "The q query parameter is joined into the SQL string and run without escaping."
    )
    assert {r["level"] for r in results} == {"warning"}


def test_export_says_in_which_list_each_result_is(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    result = export_run(
        store, flow, model, [finding(), finding(cwe=798, kind="hardcoded_secret"), finding(cwe=259)]
    )

    assert schema_errors(json.loads(result.stdout)) == []
    results = exported_results(result)
    assert [r["properties"]["cwe"] for r in results] == [89, 798, 259]
    assert [r["properties"]["list"] for r in results] == ["findings", "hardening", "findings"]
    assert {r["level"] for r in results} == {"warning"}


def test_export_of_a_run_with_no_findings_is_a_valid_log_without_results(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    result = export_run(store, flow, model, [])

    assert result.exit_code == 0, result.output
    assert schema_errors(json.loads(result.stdout)) == []
    assert exported_results(result) == []


def test_export_gives_findings_of_one_kind_one_rule_with_their_cwe_numbers(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    entries = [
        finding(kind="injection", cwe=89),
        finding(kind="secret", cwe=798),
        finding(kind="injection", cwe=78),
        finding(kind="injection", cwe=89),
    ]

    result = export_run(store, flow, model, entries)

    results = exported_results(result)
    rules = json.loads(result.stdout)["runs"][0]["tool"]["driver"]["rules"]
    assert rules == [
        {"id": "injection", "properties": {"cwe": [78, 89]}},
        {"id": "secret", "properties": {"cwe": [798]}},
    ]
    assert [(r["ruleId"], r["ruleIndex"]) for r in results] == [
        ("injection", 0),
        ("secret", 1),
        ("injection", 0),
        ("injection", 0),
    ]
    assert [r["properties"]["cwe"] for r in results] == [89, 798, 78, 89]


def test_export_lists_evidence_as_related_locations_without_repeats(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    evidence = [
        {"file": "shop/orders.py", "line": 41},
        {"file": "shop/db.py", "line": 7},
        {"file": "shop/orders.py", "line": 41},
        {"file": "./shop/orders.py", "line": 41},
        {"file": "shop/orders.py", "line": 12},
    ]

    result = export_run(store, flow, model, [finding(evidence=evidence), finding()])

    assert schema_errors(json.loads(result.stdout)) == []
    with_evidence, without = exported_results(result)
    assert [
        (
            r["physicalLocation"]["artifactLocation"]["uri"],
            r["physicalLocation"]["region"]["startLine"],
        )
        for r in with_evidence["relatedLocations"]
    ] == [("shop/orders.py", 41), ("shop/db.py", 7), ("shop/orders.py", 12)]
    assert without["relatedLocations"] == []


def test_export_records_the_endpoint_when_the_finding_has_one(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    result = export_run(store, flow, model, [finding(), finding(endpoint=None)])

    with_endpoint, without = exported_results(result)
    assert with_endpoint["properties"]["endpoint"] == {"method": "GET", "path": "/orders/search"}
    assert without["properties"]["endpoint"] is None


def test_export_makes_a_file_path_a_relative_percent_encoded_uri(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    place = {"file": "./app//my views/ü #1.py", "line": 5}

    result = export_run(store, flow, model, [finding(location=place, evidence=[place])])

    assert schema_errors(json.loads(result.stdout)) == []
    [only] = exported_results(result)
    location = only["locations"][0]["physicalLocation"]["artifactLocation"]
    assert location == {"uri": "app/my%20views/%C3%BC%20%231.py", "uriBaseId": "SRCROOT"}
    assert only["relatedLocations"][0]["physicalLocation"]["artifactLocation"] == location


def test_export_with_output_writes_the_file_and_not_standard_output(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel, tmp_path: Path
) -> None:
    target = tmp_path / "out" / "scan.sarif"
    target.parent.mkdir()

    result = export_run(store, flow, model, [finding()], "--output", str(target))

    assert result.exit_code == 0, result.output
    assert result.stdout == ""
    document = json.loads(target.read_text(encoding="utf-8"))
    assert schema_errors(document) == []
    assert len(document["runs"][0]["results"]) == 1


def test_export_reads_the_last_findings_result_of_the_run(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    run_id = run_id_in(start(flow, model))
    store.write_node_result(run_id, "auth", {"schema": "findings/1", "findings": [finding()]})
    store.write_node_result(
        run_id, "report", {"schema": "findings/1", "findings": [finding(), finding()]}
    )

    result = runner.invoke(app, ["run", "export", run_id, "--format", "sarif"])

    assert len(exported_results(result)) == 2


def test_export_fails_for_a_run_without_findings_and_for_an_unknown_run(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    run_id = run_id_in(start(flow, model))

    without = runner.invoke(app, ["run", "export", run_id, "--format", "sarif"])
    unknown = runner.invoke(app, ["run", "export", "20200101-000000-aaaa", "--format", "sarif"])

    assert without.exit_code == 1
    assert f"error: run {run_id} has no findings result to export" in without.stderr
    assert without.stdout == ""
    assert unknown.exit_code == 1
    assert "20200101-000000-aaaa" in unknown.stderr


def test_export_of_a_run_whose_stored_flow_no_longer_validates_says_it_has_no_findings(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    run_id = run_id_in(start(flow, model))
    stored = store.project_dir("demo") / "runs" / run_id / "flow.json"
    document = json.loads(stored.read_text(encoding="utf-8"))
    document["retired_key"] = True
    stored.write_text(json.dumps(document), encoding="utf-8")

    result = runner.invoke(app, ["run", "export", run_id, "--format", "sarif"])

    assert result.exit_code == 1
    assert f"error: run {run_id} has no findings result to export" in result.stderr
    assert result.stdout == ""
    assert "Traceback" not in result.output


def test_export_needs_a_format_and_refuses_an_unknown_one(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    run_id = run_id_in(start(flow, model))

    assert runner.invoke(app, ["run", "export", run_id]).exit_code == 2
    assert runner.invoke(app, ["run", "export", run_id, "--format", "xml"]).exit_code == 2


def secret_entry() -> dict[str, Any]:
    return finding(cwe=798, kind="hardcoded_secret")


def test_fail_on_findings_writes_the_log_then_exits_with_code_3_and_says_why(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel, tmp_path: Path
) -> None:
    entries = [finding(), finding(cwe=259), secret_entry()]
    plain = tmp_path / "plain.sarif"
    gated = tmp_path / "gated.sarif"

    export_run(store, flow, model, entries, "--output", str(plain))
    result = export_run(
        store, flow, model, entries, "--output", str(gated), "--fail-on", "findings"
    )

    assert result.exit_code == 3, result.output
    assert gated.read_text(encoding="utf-8") == plain.read_text(encoding="utf-8")
    assert result.stdout == ""
    assert result.stderr.splitlines() == [
        "2 findings and 1 hardening entry: failing because of --fail-on findings"
    ]


def test_fail_on_findings_passes_a_run_with_only_hardening_entries(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    result = export_run(store, flow, model, [secret_entry()], "--fail-on", "findings")

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert len(exported_results(result)) == 1


def test_fail_on_all_fails_a_run_with_only_hardening_entries(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    result = export_run(store, flow, model, [secret_entry(), secret_entry()], "--fail-on", "all")

    assert result.exit_code == 3, result.output
    assert result.stderr.splitlines() == [
        "0 findings and 2 hardening entries: failing because of --fail-on all"
    ]


def test_fail_on_passes_a_run_with_no_findings_at_all(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    for value in ("findings", "all"):
        result = export_run(store, flow, model, [], "--fail-on", value)

        assert result.exit_code == 0, result.output
        assert result.stderr == ""
        assert exported_results(result) == []


def test_fail_on_keeps_standard_output_a_valid_sarif_log_when_it_trips(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    result = export_run(store, flow, model, [finding()], "--fail-on", "findings")

    assert result.exit_code == 3
    assert schema_errors(json.loads(result.stdout)) == []
    assert "failing because of --fail-on findings" not in result.stdout
    assert "failing because of --fail-on findings" in result.stderr


def test_export_without_fail_on_exits_0_for_a_run_with_findings(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    result = export_run(store, flow, model, [finding(), secret_entry()])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert len(exported_results(result)) == 2


def test_fail_on_refuses_an_unknown_value_and_keeps_errors_at_code_1(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    run_id = run_id_in(start(flow, model))

    unknown_value = runner.invoke(
        app, ["run", "export", run_id, "--format", "sarif", "--fail-on", "critical"]
    )
    unknown_run = runner.invoke(
        app,
        ["run", "export", "20200101-000000-aaaa", "--format", "sarif", "--fail-on", "all"],
    )
    without = runner.invoke(app, ["run", "export", run_id, "--format", "sarif", "--fail-on", "all"])

    assert unknown_value.exit_code == 2
    assert unknown_run.exit_code == 1
    assert without.exit_code == 1


V3_CRITICAL = "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"
V3_LOW = "CVSS:3.1/AV:N/AC:H/PR:N/UI:R/S:U/C:L/I:N/A:N"
V3_MEDIUM = "CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:C/C:L/I:L/A:N"
V3_NONE = "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:N"
V4_CRITICAL = "CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N"
V4_MEDIUM = "CVSS:4.0/AV:L/AC:L/AT:N/PR:N/UI:A/VC:L/VI:N/VA:N/SC:N/SI:N/SA:N"
V4_HIGH = "CVSS:4.0/AV:N/AC:L/AT:N/PR:L/UI:N/VC:H/VI:N/VA:N/SC:N/SI:N/SA:N"
V4_NONE = "CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:N/VI:N/VA:N/SC:N/SI:N/SA:N"

DETAIL_KEYS = {
    "cvss_v3_1",
    "cvss_v4_0",
    "cvss_reason",
    "impact",
    "reproduction",
    "remediation",
}

CONFIG_FINDING = finding(
    title="Hard-coded signing key",
    kind="hardcoded_secret",
    cwe=798,
    location={"file": "config.py", "line": 3},
    endpoint=None,
    reason="The JWT secret is a string literal.",
)


def report(number: int, title: str, **changes: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "finding": number,
        "title": title,
        "cvss_v3_1": V3_CRITICAL,
        "cvss_v4_0": V4_CRITICAL,
        "cvss_reason": "No login is needed and the whole database can be read.",
        "impact": "An attacker reads every order.",
        "reproduction": "Send GET /orders/search?q=%27 and read the error.",
        "remediation": "Pass q as a bound parameter.",
    }
    return {**entry, **changes}


def export_with_reports(
    store: LocalRunStore,
    flow: Path,
    model: ScriptedChatModel,
    entries: list[dict[str, Any]],
    reports: list[dict[str, Any]],
) -> Result:
    run_id = run_id_in(start(flow, model))
    store.write_node_result(run_id, "auth", {"schema": "findings/1", "findings": entries})
    store.write_node_result(run_id, "report", {"schema": "finding-reports/1", "reports": reports})
    return runner.invoke(app, ["run", "export", run_id, "--format", "sarif"])


def test_export_puts_the_report_of_every_finding_into_its_result(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    low = report(
        2,
        CONFIG_FINDING["title"],
        cvss_v3_1=V3_LOW,
        cvss_v4_0=V4_HIGH,
        impact="An attacker signs any token.",
    )
    sql = report(1, finding()["title"])

    result = export_with_reports(store, flow, model, [finding(), CONFIG_FINDING], [sql, low])

    assert result.exit_code == 0, result.output
    assert schema_errors(json.loads(result.stdout)) == []
    first, second = exported_results(result)
    assert first["level"] == "error"
    assert first["properties"] == {
        "cwe": 89,
        "list": "findings",
        "endpoint": {"method": "GET", "path": "/orders/search"},
        "cvss_v3_1": {"vector": V3_CRITICAL, "score": 9.8, "rating": "critical"},
        "cvss_v4_0": {"vector": V4_CRITICAL, "score": 9.3, "rating": "critical"},
        "cvss_reason": sql["cvss_reason"],
        "impact": sql["impact"],
        "reproduction": sql["reproduction"],
        "remediation": sql["remediation"],
    }
    assert second["level"] == "error"
    assert second["properties"]["cvss_v3_1"] == {"vector": V3_LOW, "score": 3.1, "rating": "low"}
    assert second["properties"]["cvss_v4_0"] == {
        "vector": V4_HIGH,
        "score": 7.1,
        "rating": "high",
    }
    assert second["properties"]["impact"] == "An attacker signs any token."
    assert second["properties"]["endpoint"] is None


def test_export_keeps_the_level_of_a_hardening_result_with_and_without_a_report(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    other = CONFIG_FINDING | {"title": "Other key", "location": {"file": "k.py", "line": 9}}
    result = export_with_reports(
        store,
        flow,
        model,
        [CONFIG_FINDING, other],
        [report(1, CONFIG_FINDING["title"], cvss_v3_1=V3_LOW, cvss_v4_0=V4_NONE)],
    )

    reported, unreported = exported_results(result)
    assert [reported["properties"]["list"], unreported["properties"]["list"]] == ["hardening"] * 2
    assert (reported["level"], unreported["level"]) == ("note", "warning")


def test_export_gives_a_finding_without_a_report_a_warning_and_no_details(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    result = export_with_reports(
        store,
        flow,
        model,
        [finding(), CONFIG_FINDING],
        [report(2, CONFIG_FINDING["title"], cvss_v3_1=V3_LOW, cvss_v4_0=V4_NONE)],
    )

    assert schema_errors(json.loads(result.stdout)) == []
    without, with_report = exported_results(result)
    assert without["level"] == "warning"
    assert set(without["properties"]) == {"cwe", "list", "endpoint"}
    assert with_report["level"] == "note"
    assert set(with_report["properties"]) >= DETAIL_KEYS


@pytest.mark.parametrize(
    "bad",
    [
        {"title": "A different title"},
        {"finding": 2},
        {"cvss_v3_1": "CVSS:3.1/AV:N"},
        {"cvss_v4_0": V3_CRITICAL},
    ],
    ids=["wrong title", "wrong number", "invalid 3.1 vector", "invalid 4.0 vector"],
)
def test_export_ignores_a_report_that_does_not_fit_the_finding(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel, bad: dict[str, Any]
) -> None:
    result = export_with_reports(
        store, flow, model, [finding()], [report(1, finding()["title"]) | bad]
    )

    [only] = exported_results(result)
    assert only["level"] == "warning"
    assert set(only["properties"]) == {"cwe", "list", "endpoint"}


@pytest.mark.parametrize(
    ("v3_1", "v4_0", "level"),
    [
        (V3_LOW, V4_MEDIUM, "warning"),
        (V3_MEDIUM, V4_HIGH, "error"),
        (V3_CRITICAL, V4_NONE, "error"),
        (V3_MEDIUM, V4_NONE, "warning"),
        (V3_LOW, V4_NONE, "note"),
        (V3_NONE, V4_NONE, "note"),
    ],
)
def test_export_sets_the_level_from_the_higher_cvss_rating(
    store: LocalRunStore,
    flow: Path,
    model: ScriptedChatModel,
    v3_1: str,
    v4_0: str,
    level: str,
) -> None:
    result = export_with_reports(
        store,
        flow,
        model,
        [finding()],
        [report(1, finding()["title"], cvss_v3_1=v3_1, cvss_v4_0=v4_0)],
    )

    [only] = exported_results(result)
    assert only["level"] == level


def test_export_uses_the_first_usable_report_of_a_finding(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    title = finding()["title"]
    reports = [
        report(1, title, cvss_v3_1="not a vector", impact="unusable"),
        report(1, title, cvss_v3_1=V3_MEDIUM, cvss_v4_0=V4_MEDIUM, impact="first usable"),
        report(1, title, impact="second usable"),
    ]

    result = export_with_reports(store, flow, model, [finding()], reports)

    [only] = exported_results(result)
    assert only["properties"]["impact"] == "first usable"
    assert only["level"] == "warning"


def test_export_reads_the_last_finding_reports_result_of_the_run(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    run_id = run_id_in(start(flow, model))
    title = finding()["title"]
    store.write_node_result(run_id, "list", {"schema": "findings/1", "findings": [finding()]})
    store.write_node_result(
        run_id, "auth", {"schema": "finding-reports/1", "reports": [report(1, title, impact="old")]}
    )
    store.write_node_result(
        run_id, "report", {"schema": "finding-reports/1", "reports": [report(1, title)]}
    )

    result = runner.invoke(app, ["run", "export", run_id, "--format", "sarif"])

    [only] = exported_results(result)
    assert only["properties"]["impact"] == "An attacker reads every order."
