import json
import re
import shutil
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage
from typer.testing import CliRunner, Result

from audit_fixtures import needs_node, valid_ledger, valid_records
from demo import create_project
from fakes import FakeProvider, ScriptedChatModel, chat_for, provider_for, text
from muninn.adapters.node_scripts import NodeSkillScripts
from muninn.adapters.run_store import LocalRunStore
from muninn.adapters.spend_book import LocalSpendBook
from muninn.cli.app import app
from muninn.core import skills
from muninn.core.errors import ModelCallError, UsageLimitError
from muninn.core.models import Billing, RunStatus
from muninn.core.pricing import TokenUsage
from muninn.core.skills import skill_path
from sample_prices import sample_price

runner = CliRunner()

TASK = "Run a full audit of /target."
FINGERPRINTS = ("src-handler-missing-check", "src-parser-size-hypothesis", "src-router-auth-bypass")
CLEAN_CRITIC = '{"missing_units": [], "reassign_ids": [], "resolved_prior_leads": [], "stop": true}'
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


def flow_file(tmp_path: Path, subagent_model: str | None = None, critic_rounds: int = 0) -> Path:
    folder = tmp_path / "flow"
    folder.mkdir()
    (folder / "task.md").write_text(TASK, encoding="utf-8")
    flow = FLOW if subagent_model is None else FLOW + f"    subagent_model: {subagent_model}\n"
    if critic_rounds:
        flow += f"    critic_rounds: {critic_rounds}\n"
    (folder / "flow.yaml").write_text(flow, encoding="utf-8")
    return folder / "flow.yaml"


def auditor(*, writes_output: bool, hunter: bool = True) -> ScriptedChatModel:
    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        first = messages[0]
        if not isinstance(first, SystemMessage) or not first.text.startswith("You are the main"):
            if "final-clean coverage critic" in messages[1].text:
                return text(CLEAN_CRITIC)
            return text("sub-agent answer")
        if any(isinstance(message, ToolMessage) for message in messages):
            return text("audit finished")
        files = {"REPORT.md": "# Report\n"}
        if writes_output:
            scripts = NodeSkillScripts(skill_path("security-audit"))
            files = {
                "coverage-ledger.json": valid_ledger(scripts, FINGERPRINTS),
                "findings.json": json.dumps(valid_records()),
                "run-metadata.json": '{"run_status": "complete"}',
                "architecture.md": "# Architecture\n",
                "REPORT.md": "# Report\n",
            }
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "id": f"w{n}",
                    "name": "write_file",
                    "args": {"path": f"/output/{name}", "content": body},
                }
                for n, (name, body) in enumerate(files.items())
            ]
            + (
                [
                    {
                        "id": "hunter",
                        "name": "spawn_subagent",
                        "args": {"role": "research", "prompt": "HUNT", "agent_id": "hunter-1"},
                    }
                ]
                if writes_output and hunter
                else []
            ),
            usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
        )

    return ScriptedChatModel(respond=respond, answer=lambda messages: {})


def start(
    muninn_home: Path,
    tmp_path: Path,
    model: ScriptedChatModel,
    provider: FakeProvider | None = None,
    subagent_model: str | None = None,
    critic_rounds: int = 0,
) -> Result:
    create_project(LocalRunStore(muninn_home), tmp_path)
    return runner.invoke(
        app,
        [
            "run",
            "start",
            "demo",
            "--flow",
            str(flow_file(tmp_path, subagent_model, critic_rounds)),
        ],
        obj={"model_provider": provider or provider_for(model)},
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
    assert node_column(shown.output)[:2] == ["Node", "audit (audit)"]
    assert "Total tokens in/out: 300/20." in shown.output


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


SUB_PROMPTS = ("UNIT-1 check the router", "UNIT-2 check the store", "UNIT-3 check the parser")


def hunter(n: int) -> dict[str, str]:
    return {"agent_id": "hunter-1"} if n == 0 else {}


def spawning_auditor() -> ScriptedChatModel:
    written = auditor(writes_output=True, hunter=False)

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        first = messages[0]
        if not isinstance(first, SystemMessage) or not first.text.startswith("You are the main"):
            return text(f"answer to {messages[1].text}")
        turns = sum(isinstance(message, AIMessage) for message in messages)
        if turns == 0:
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": f"s{n}",
                        "name": "spawn_subagent",
                        "args": {"role": "research", "prompt": prompt, **hunter(n)},
                    }
                    for n, prompt in enumerate(SUB_PROMPTS)
                ],
                usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
            )
        tool_free = [message for message in messages if not isinstance(message, ToolMessage)]
        return written.respond(tool_free[:1] if turns == 1 else messages)

    return ScriptedChatModel(respond=respond, answer=lambda messages: {})


def table_rows(output: str, title: str) -> list[list[str]]:
    rows: list[list[str]] = []
    lines = output.splitlines()
    titled = [line.strip() for line in lines].index(title)
    for line in lines[titled + 1 :]:
        if not re.match("[│┃┏┡└]", line):
            if rows:
                break
            continue
        if re.match("[│]", line):
            rows.append([cell.strip() for cell in re.split("│", line)[1:-1]])
    return rows


@pytest.mark.usefixtures("skill_copy")
def test_run_show_and_node_show_list_the_sub_agents_of_an_audit_node(
    muninn_home: Path, tmp_path: Path
) -> None:
    started = start(muninn_home, tmp_path, spawning_auditor())
    assert started.exit_code == 0, started.output
    [run] = LocalRunStore(muninn_home).list_runs()
    cost = sample_price("scripted").cost(TokenUsage(100, 0, 5))
    expected = [[str(n), "research", "done", ANY_TIME, "100/5", f"${cost:.4f}"] for n in (1, 2, 3)]

    for command in (["run", "show", run.id], ["node", "show", run.id, "audit"]):
        shown = runner.invoke(app, command, terminal_width=200)
        assert shown.exit_code == 0, shown.output
        rows = table_rows(shown.output, "Sub-agents of audit")
        assert [[*row[:3], ANY_TIME, *row[4:]] for row in rows] == expected
        assert all(re.fullmatch(r"\d+\.\ds", row[3]) for row in rows)


ANY_TIME = "<time>"


@pytest.mark.usefixtures("skill_copy")
def test_node_show_with_a_sub_agent_number_prints_only_that_conversation(
    muninn_home: Path, tmp_path: Path
) -> None:
    start(muninn_home, tmp_path, spawning_auditor())
    store = LocalRunStore(muninn_home)
    [run] = store.list_runs()
    prompt = store.read_subagent_messages(run.id, "audit", 2)[1]["content"]

    shown = runner.invoke(app, ["node", "show", run.id, "audit", "--subagent", "2"])

    assert shown.exit_code == 0, shown.output
    assert shown.output.startswith(
        f"Sub-agent 2 of node audit of run {run.id}: done (research, codex:scripted, subscription"
    )
    assert "[system] You are a research sub-agent" in shown.output
    assert f"[main] {prompt}" in shown.output
    assert f"[assistant] answer to {prompt}" in shown.output
    assert [p for p in SUB_PROMPTS if p in shown.output] == [prompt]
    assert TASK not in shown.output


def show_subagent(run_id: str, number: int = 1) -> str:
    shown = runner.invoke(app, ["node", "show", run_id, "audit", "--subagent", str(number)])
    assert shown.exit_code == 0, shown.output
    return shown.output


@pytest.mark.usefixtures("skill_copy")
def test_node_show_with_a_sub_agent_number_prints_its_agent_id(
    muninn_home: Path, tmp_path: Path
) -> None:
    start(muninn_home, tmp_path, spawning_auditor())
    store = LocalRunStore(muninn_home)
    [run] = store.list_runs()
    [first, *_] = store.list_subagents(run.id, "audit")
    store.save_subagent(run.id, "audit", replace(first, agent_id="hunter-1"))

    lines = show_subagent(run.id, first.number).splitlines()

    assert lines[0].startswith(f"Sub-agent {first.number} of node audit of run {run.id}: done (")
    assert lines[1] == "Agent ID: hunter-1"
    assert lines[2:4] == ["", "Conversation:"]


@pytest.mark.usefixtures("skill_copy")
def test_node_show_writes_out_a_control_character_in_a_stored_agent_id(
    muninn_home: Path, tmp_path: Path
) -> None:
    start(muninn_home, tmp_path, spawning_auditor())
    store = LocalRunStore(muninn_home)
    [run] = store.list_runs()
    [first, *_] = store.list_subagents(run.id, "audit")
    store.save_subagent(run.id, "audit", replace(first, agent_id="hunter\x1b[2J"))

    output = show_subagent(run.id, first.number)

    assert "\x1b" not in output
    assert "Agent ID: hunter\\x1b[2J" in output


@pytest.mark.usefixtures("skill_copy")
def test_node_show_of_a_sub_agent_without_an_agent_id_prints_no_such_line(
    muninn_home: Path, tmp_path: Path
) -> None:
    start(muninn_home, tmp_path, spawning_auditor())
    store = LocalRunStore(muninn_home)
    [run] = store.list_runs()
    [first] = [s for s in store.list_subagents(run.id, "audit") if s.agent_id is None][:1]

    lines = show_subagent(run.id, first.number).splitlines()

    assert "Agent ID" not in "\n".join(lines)
    assert lines[1:3] == ["", "Conversation:"]


@pytest.mark.usefixtures("skill_copy")
def test_node_show_of_an_unknown_sub_agent_is_an_error(muninn_home: Path, tmp_path: Path) -> None:
    start(muninn_home, tmp_path, spawning_auditor())
    [run] = LocalRunStore(muninn_home).list_runs()

    shown = runner.invoke(app, ["node", "show", run.id, "audit", "--subagent", "9"])

    assert shown.exit_code == 1
    assert "has no sub-agent 9; sub-agents: 1, 2, 3" in shown.output
    assert "Traceback" not in shown.output


COST_LINE = re.compile(r"Cost: (\$[\d.]+ \([^)]*\))\.")


def sub_agent_on(billing: Billing, model: ScriptedChatModel) -> FakeProvider:
    return FakeProvider(
        chat_for(model),
        providers=frozenset({"codex", "openai"}),
        named={"openai:scripted": chat_for(model, billing)},
    )


@pytest.mark.usefixtures("skill_copy")
def test_the_cost_of_a_run_names_the_billing_of_its_sub_agents_too(
    muninn_home: Path, tmp_path: Path
) -> None:
    model = spawning_auditor()
    started = start(
        muninn_home, tmp_path, model, sub_agent_on(Billing.API, model), "openai:scripted"
    )
    assert started.exit_code == 0, started.output
    [run] = LocalRunStore(muninn_home).list_runs()

    shown = runner.invoke(app, ["run", "show", run.id], terminal_width=200)
    project = runner.invoke(app, ["project", "show", "demo"], env={"COLUMNS": "200"})

    assert shown.exit_code == 0, shown.output
    match = COST_LINE.search(shown.output)
    assert match is not None, shown.output
    assert match.group(1).endswith("(api; subscription, API list price)")
    assert match.group(1) in project.output


@pytest.mark.usefixtures("skill_copy")
def test_the_spending_book_charges_the_main_agent_and_the_sub_agents_to_their_own_providers(
    muninn_home: Path, tmp_path: Path
) -> None:
    model = spawning_auditor()
    flow = flow_file(tmp_path, "openai:scripted")
    flow.write_text(flow.read_text().replace("codex:scripted", "anthropic:scripted"))
    provider = FakeProvider(
        chat_for(model, Billing.API),
        providers=frozenset({"anthropic", "openai"}),
        named={"openai:scripted": chat_for(model, Billing.API)},
    )
    store = LocalRunStore(muninn_home)
    create_project(store, tmp_path)

    started = runner.invoke(
        app, ["run", "start", "demo", "--flow", str(flow)], obj={"model_provider": provider}
    )

    assert started.exit_code == 0, started.output
    [run] = store.list_runs()
    [node] = store.list_node_runs(run.id)
    subagents = store.list_subagents(run.id, "audit")
    assert node.cost_usd is not None
    sub_cost = sum(s.cost_usd or 0.0 for s in subagents)
    assert len(subagents) >= 3
    assert sub_cost > 0
    book = LocalSpendBook(muninn_home).providers()
    assert set(book) == {"anthropic", "openai"}
    assert book["openai"].spent_usd == pytest.approx(sub_cost), "the sub-agents ran on openai"
    assert book["anthropic"].spent_usd == pytest.approx(node.cost_usd - sub_cost), "main agent"
    assert LocalSpendBook(muninn_home).run_spent(run.id) == pytest.approx(node.cost_usd)


@pytest.mark.usefixtures("skill_copy")
def test_the_cost_label_is_unchanged_when_main_and_sub_agents_are_on_a_subscription(
    muninn_home: Path, tmp_path: Path
) -> None:
    model = spawning_auditor()
    started = start(
        muninn_home,
        tmp_path,
        model,
        sub_agent_on(Billing.SUBSCRIPTION, model),
        "openai:scripted",
    )
    assert started.exit_code == 0, started.output
    [run] = LocalRunStore(muninn_home).list_runs()

    shown = runner.invoke(app, ["run", "show", run.id], terminal_width=200)
    project = runner.invoke(app, ["project", "show", "demo"], env={"COLUMNS": "200"})

    match = COST_LINE.search(shown.output)
    assert match is not None, shown.output
    assert re.fullmatch(r"\$[\d.]+ \(subscription, API list price\)", match.group(1))
    assert match.group(1) in project.output


@pytest.mark.usefixtures("skill_copy")
def test_node_show_writes_out_a_control_character_in_a_tool_call_name(
    muninn_home: Path, tmp_path: Path
) -> None:
    start(muninn_home, tmp_path, spawning_auditor())
    store = LocalRunStore(muninn_home)
    [run] = store.list_runs()
    call = {"id": "c1", "name": "read\x1b[2Jfile", "args": {}}
    line = {"role": "assistant", "content": "", "tool_calls": [call]}
    store.append_message(run.id, "audit", line)
    store.append_subagent_message(run.id, "audit", 1, line)

    for command in (
        ["node", "show", run.id, "audit"],
        ["node", "show", run.id, "audit", "--subagent", "1"],
    ):
        shown = runner.invoke(app, command)

        assert shown.exit_code == 0, shown.output
        assert "\x1b" not in shown.output
        assert "call read\\x1b[2Jfile(" in shown.output


def remove_node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty = tmp_path / "no-programs"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))


def assert_node_missing(result: Result) -> None:
    assert result.exit_code == 1, result.output
    assert "the node command is not on PATH" in " ".join(result.output.split())
    assert "Traceback" not in result.output


@pytest.mark.usefixtures("skill_copy")
def test_run_start_without_node_is_an_error_before_any_model_call_and_records_no_run(
    muninn_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = auditor(writes_output=False)
    remove_node(tmp_path, monkeypatch)

    started = start(muninn_home, tmp_path, model)

    assert_node_missing(started)
    assert model.requests == []
    assert LocalRunStore(muninn_home).list_runs() == []


@pytest.mark.usefixtures("skill_copy")
@pytest.mark.parametrize("command", ["resume", "rerun"])
def test_run_resume_and_rerun_without_node_are_errors_before_any_model_call(
    muninn_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    model = auditor(writes_output=False)
    assert start(muninn_home, tmp_path, model).exit_code == 1
    store = LocalRunStore(muninn_home)
    [run] = store.list_runs()
    calls = len(model.requests)
    remove_node(tmp_path, monkeypatch)
    flow = str(tmp_path / "flow" / "flow.yaml")
    arguments = {
        "resume": ["run", "resume", run.id],
        "rerun": ["run", "rerun", run.id, "--from", "audit", "--flow", flow],
    }[command]

    result = runner.invoke(app, arguments, obj={"model_provider": provider_for(model)})

    assert_node_missing(result)
    assert len(model.requests) == calls
    assert [row.id for row in store.list_runs()] == [run.id]


FINDINGS_AFTER_AUDIT = (
    FLOW
    + """\
  - id: vulnerabilities
    kind: agent
    prompt: vulnerabilities.md
    output: findings
"""
)

ENTRY = {
    "title": "SQL injection in order search",
    "kind": "sql_injection",
    "cwe": 89,
    "location": {"file": "shop/orders.py", "line": 41},
    "endpoint": {"method": "GET", "path": "/orders/search"},
    "reason": "The q query parameter is joined into the SQL string and run without escaping.",
    "evidence": [],
}


def audit_then_findings(muninn_home: Path, tmp_path: Path) -> str:
    audit = auditor(writes_output=True)

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        if messages[0].text == "VULNERABILITIES":
            return text("Looked.")
        return audit.respond(messages)

    def answer(messages: Sequence[BaseMessage]) -> dict[str, object]:
        return {"findings": [ENTRY]} if messages[0].text == "VULNERABILITIES" else {}

    folder = tmp_path / "flow"
    folder.mkdir()
    (folder / "task.md").write_text(TASK, encoding="utf-8")
    (folder / "vulnerabilities.md").write_text("VULNERABILITIES", encoding="utf-8")
    (folder / "flow.yaml").write_text(FINDINGS_AFTER_AUDIT, encoding="utf-8")
    create_project(LocalRunStore(muninn_home), tmp_path)
    started = runner.invoke(
        app,
        ["run", "start", "demo", "--flow", str(folder / "flow.yaml")],
        obj={"model_provider": provider_for(ScriptedChatModel(respond=respond, answer=answer))},
    )
    assert started.exit_code == 0, started.output
    [run] = LocalRunStore(muninn_home).list_runs()
    return run.id


@needs_node
@pytest.mark.usefixtures("skill_copy")
def test_sarif_export_of_a_flow_with_an_audit_node_and_a_findings_node_is_not_refused(
    muninn_home: Path, tmp_path: Path
) -> None:
    run_id = audit_then_findings(muninn_home, tmp_path)

    result = runner.invoke(app, ["run", "export", run_id, "--format", "sarif"])

    assert result.exit_code == 0, result.output
    [only] = json.loads(result.stdout)["runs"][0]["results"]
    assert only["ruleId"] == "sql_injection"


@needs_node
@pytest.mark.usefixtures("skill_copy")
def test_sarif_export_of_such_a_run_without_its_findings_result_gives_the_plain_error(
    muninn_home: Path, tmp_path: Path
) -> None:
    run_id = audit_then_findings(muninn_home, tmp_path)
    (LocalRunStore(muninn_home).project_dir("demo") / "runs" / run_id / "nodes").joinpath(
        "vulnerabilities", "result.json"
    ).unlink()

    result = runner.invoke(app, ["run", "export", run_id, "--format", "sarif"])

    assert result.exit_code == 1
    assert f"error: run {run_id} has no findings result to export" in result.stderr
    assert "--format audit" not in result.stderr


@pytest.mark.usefixtures("skill_copy")
def test_run_show_prints_the_rounds_and_the_last_counts_of_the_coverage_critic(
    muninn_home: Path, tmp_path: Path
) -> None:
    started = start(muninn_home, tmp_path, auditor(writes_output=True), critic_rounds=2)
    assert started.exit_code == 0, started.output
    [run] = LocalRunStore(muninn_home).list_runs()

    shown = runner.invoke(app, ["run", "show", run.id], terminal_width=200)

    assert shown.exit_code == 0, shown.output
    assert (
        "Coverage critic of audit node audit: 0 corrections sent, "
        "last reply named 0 missing units and 0 units to reassign"
    ) in shown.output
    assert table_rows(shown.output, "Sub-agents of audit")[0][1:3] == ["research", "done"]


@pytest.mark.usefixtures("skill_copy")
def test_run_show_prints_no_critic_line_when_the_node_ran_without_rounds(
    muninn_home: Path, tmp_path: Path
) -> None:
    start(muninn_home, tmp_path, auditor(writes_output=True))
    [run] = LocalRunStore(muninn_home).list_runs()

    shown = runner.invoke(app, ["run", "show", run.id], terminal_width=200)

    assert shown.exit_code == 0, shown.output
    assert "Coverage critic" not in shown.output


@pytest.mark.usefixtures("skill_copy")
def test_run_show_of_an_old_stored_result_without_the_critic_field_prints_as_before(
    muninn_home: Path, tmp_path: Path
) -> None:
    start(muninn_home, tmp_path, auditor(writes_output=True), critic_rounds=2)
    store = LocalRunStore(muninn_home)
    [run] = store.list_runs()
    saved = store.read_node_result(run.id, "audit")
    assert saved is not None
    saved.pop("coverage_critic")
    store.write_node_result(run.id, "audit", saved)

    shown = runner.invoke(app, ["run", "show", run.id], terminal_width=200)

    assert shown.exit_code == 0, shown.output
    assert "Coverage critic" not in shown.output
    assert "Traceback" not in shown.output


@pytest.mark.usefixtures("skill_copy")
def test_run_show_uses_the_singular_for_one_correction_and_one_unit(
    muninn_home: Path, tmp_path: Path
) -> None:
    start(muninn_home, tmp_path, auditor(writes_output=True), critic_rounds=2)
    store = LocalRunStore(muninn_home)
    [run] = store.list_runs()
    saved = store.read_node_result(run.id, "audit")
    assert saved is not None
    saved["coverage_critic"] = {"corrections": 1, "missing_units": 1, "reassign_ids": 1}
    store.write_node_result(run.id, "audit", saved)

    shown = runner.invoke(app, ["run", "show", run.id], terminal_width=200)

    assert shown.exit_code == 0, shown.output
    assert (
        "Coverage critic of audit node audit: 1 correction sent, "
        "last reply named 1 missing unit and 1 unit to reassign"
    ) in shown.output


def stored_with_open_work(muninn_home: Path, tmp_path: Path, open_work: dict[str, object]) -> str:
    start(muninn_home, tmp_path, auditor(writes_output=True), critic_rounds=2)
    store = LocalRunStore(muninn_home)
    [run] = store.list_runs()
    saved = store.read_node_result(run.id, "audit")
    assert saved is not None
    saved["open_work"] = open_work
    store.write_node_result(run.id, "audit", saved)
    shown = runner.invoke(app, ["run", "show", run.id], terminal_width=200)
    assert shown.exit_code == 0, shown.output
    assert "Traceback" not in shown.output
    return shown.output


def open_work_line(output: str) -> str:
    [line] = [line for line in output.splitlines() if line.startswith("Open work of audit node")]
    return line


@pytest.mark.usefixtures("skill_copy")
def test_run_show_prints_that_no_work_round_was_sent_and_nothing_is_open(
    muninn_home: Path, tmp_path: Path
) -> None:
    started = start(muninn_home, tmp_path, auditor(writes_output=True), critic_rounds=2)
    assert started.exit_code == 0, started.output
    [run] = LocalRunStore(muninn_home).list_runs()

    shown = runner.invoke(app, ["run", "show", run.id], terminal_width=200)

    assert shown.exit_code == 0, shown.output
    assert open_work_line(shown.output) == (
        "Open work of audit node audit: 0 work rounds sent, nothing open at the end"
    )
    lines = shown.output.splitlines()
    assert lines.index(open_work_line(shown.output)) + 1 == next(
        n for n, line in enumerate(lines) if line.startswith("Coverage critic of audit node")
    )


@pytest.mark.usefixtures("skill_copy")
def test_run_show_says_nothing_is_open_after_one_work_round(
    muninn_home: Path, tmp_path: Path
) -> None:
    saved = {"rounds": 1, "unfinished_units": 0, "unrecorded_fingerprints": 0, "missing": []}

    output = stored_with_open_work(muninn_home, tmp_path, saved)

    assert open_work_line(output) == (
        "Open work of audit node audit: 1 work round sent, nothing open at the end"
    )


@pytest.mark.usefixtures("skill_copy")
def test_run_show_lists_what_was_still_open_when_the_audit_ended(
    muninn_home: Path, tmp_path: Path
) -> None:
    saved = {
        "rounds": 2,
        "unfinished_units": 6,
        "unrecorded_fingerprints": 10,
        "missing": ["architecture.md", "coverage units"],
    }

    output = stored_with_open_work(muninn_home, tmp_path, saved)

    assert open_work_line(output) == (
        "Open work of audit node audit: 2 work rounds sent, at the end 6 units with no result, "
        "10 fingerprints with no record, no architecture.md, no coverage unit"
    )


@pytest.mark.usefixtures("skill_copy")
def test_run_show_uses_the_singular_and_leaves_out_what_is_zero(
    muninn_home: Path, tmp_path: Path
) -> None:
    saved = {
        "rounds": 1,
        "unfinished_units": 1,
        "unrecorded_fingerprints": 0,
        "missing": ["architecture.md"],
    }

    output = stored_with_open_work(muninn_home, tmp_path, saved)

    assert open_work_line(output) == (
        "Open work of audit node audit: 1 work round sent, at the end 1 unit with no result, "
        "no architecture.md"
    )


@pytest.mark.usefixtures("skill_copy")
def test_run_show_names_a_report_that_was_missing_when_the_audit_ended(
    muninn_home: Path, tmp_path: Path
) -> None:
    saved = {
        "rounds": 2,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": ["REPORT.md"],
    }

    output = stored_with_open_work(muninn_home, tmp_path, saved)

    assert open_work_line(output) == (
        "Open work of audit node audit: 2 work rounds sent, at the end no REPORT.md"
    )


@pytest.mark.usefixtures("skill_copy")
def test_run_show_names_a_report_older_than_the_records(muninn_home: Path, tmp_path: Path) -> None:
    saved = {
        "rounds": 3,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": True,
    }

    output = stored_with_open_work(muninn_home, tmp_path, saved)

    assert open_work_line(output) == (
        "Open work of audit node audit: 3 work rounds sent, at the end a REPORT.md older than "
        "the records"
    )


@pytest.mark.usefixtures("skill_copy")
def test_run_show_lists_a_stale_report_after_the_units_the_fingerprints_and_the_missing_files(
    muninn_home: Path, tmp_path: Path
) -> None:
    saved = {
        "rounds": 4,
        "unfinished_units": 1,
        "unrecorded_fingerprints": 2,
        "missing": ["architecture.md"],
        "stale_report": True,
    }

    output = stored_with_open_work(muninn_home, tmp_path, saved)

    assert open_work_line(output) == (
        "Open work of audit node audit: 4 work rounds sent, at the end 1 unit with no result, "
        "2 fingerprints with no record, no architecture.md, a REPORT.md older than the records"
    )


@pytest.mark.usefixtures("skill_copy")
def test_run_show_says_nothing_is_open_when_the_stale_flag_is_false(
    muninn_home: Path, tmp_path: Path
) -> None:
    saved = {
        "rounds": 2,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": [],
        "stale_report": False,
    }

    output = stored_with_open_work(muninn_home, tmp_path, saved)

    assert open_work_line(output) == (
        "Open work of audit node audit: 2 work rounds sent, nothing open at the end"
    )


@pytest.mark.usefixtures("skill_copy")
def test_run_show_writes_out_a_control_character_of_the_open_work_line(
    muninn_home: Path, tmp_path: Path
) -> None:
    saved = {
        "rounds": 1,
        "unfinished_units": 0,
        "unrecorded_fingerprints": 0,
        "missing": ["architecture.md\x1b[2J"],
    }

    output = stored_with_open_work(muninn_home, tmp_path, saved)

    assert "\x1b" not in output
    assert "no architecture.md\\x1b[2J" in open_work_line(output)


@pytest.mark.usefixtures("skill_copy")
def test_run_show_prints_no_open_work_line_when_the_node_ran_without_rounds(
    muninn_home: Path, tmp_path: Path
) -> None:
    start(muninn_home, tmp_path, auditor(writes_output=True))
    [run] = LocalRunStore(muninn_home).list_runs()

    shown = runner.invoke(app, ["run", "show", run.id], terminal_width=200)

    assert shown.exit_code == 0, shown.output
    assert "Open work" not in shown.output


@pytest.mark.usefixtures("skill_copy")
def test_run_show_of_an_old_stored_result_without_the_open_work_field_prints_as_before(
    muninn_home: Path, tmp_path: Path
) -> None:
    start(muninn_home, tmp_path, auditor(writes_output=True), critic_rounds=2)
    store = LocalRunStore(muninn_home)
    [run] = store.list_runs()
    saved = store.read_node_result(run.id, "audit")
    assert saved is not None
    saved.pop("open_work")
    store.write_node_result(run.id, "audit", saved)

    shown = runner.invoke(app, ["run", "show", run.id], terminal_width=200)

    assert shown.exit_code == 0, shown.output
    assert "Open work" not in shown.output
    assert "Coverage critic of audit node audit" in shown.output
    assert "Traceback" not in shown.output


@pytest.mark.usefixtures("skill_copy")
def test_run_show_prints_the_model_retries_of_the_main_conversation(
    muninn_home: Path, tmp_path: Path
) -> None:
    start(muninn_home, tmp_path, auditor(writes_output=True))
    store = LocalRunStore(muninn_home)
    [run] = store.list_runs()
    saved = store.read_node_result(run.id, "audit")
    assert saved is not None
    store.write_node_result(run.id, "audit", {**saved, "model_retries": 2})

    shown = runner.invoke(app, ["run", "show", run.id], terminal_width=200)

    assert shown.exit_code == 0, shown.output
    assert "Model retries of audit node audit: 2" in shown.output


@pytest.mark.usefixtures("skill_copy")
def test_run_show_prints_no_model_retries_line_when_there_were_none(
    muninn_home: Path, tmp_path: Path
) -> None:
    start(muninn_home, tmp_path, auditor(writes_output=True))
    [run] = LocalRunStore(muninn_home).list_runs()

    shown = runner.invoke(app, ["run", "show", run.id], terminal_width=200)

    assert shown.exit_code == 0, shown.output
    assert "Model retries" not in shown.output


@pytest.mark.usefixtures("skill_copy")
def test_node_show_of_a_sub_agent_prints_its_model_retries_only_when_there_were_some(
    muninn_home: Path, tmp_path: Path
) -> None:
    start(muninn_home, tmp_path, spawning_auditor())
    store = LocalRunStore(muninn_home)
    [run] = store.list_runs()
    [first, second, *_] = store.list_subagents(run.id, "audit")
    store.save_subagent(run.id, "audit", replace(first, model_retries=3))

    retried = show_subagent(run.id, first.number).splitlines()
    plain = show_subagent(run.id, second.number)

    assert "Model retries: 3" in retried[:3]
    assert "Model retries" not in plain


@pytest.mark.usefixtures("skill_copy")
def test_node_show_of_a_sub_agent_prints_its_send_backs_only_when_there_were_some(
    muninn_home: Path, tmp_path: Path
) -> None:
    start(muninn_home, tmp_path, spawning_auditor())
    store = LocalRunStore(muninn_home)
    [run] = store.list_runs()
    [first, second, *_] = store.list_subagents(run.id, "audit")
    store.save_subagent(run.id, "audit", replace(first, send_backs=2))

    sent_back = show_subagent(run.id, first.number).splitlines()
    plain = show_subagent(run.id, second.number)

    assert "Reply send-backs: 2" in sent_back[:3]
    assert "send-backs" not in plain


def stopping_after_the_output(error: Exception) -> ScriptedChatModel:
    written = auditor(writes_output=True)

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        first = messages[0]
        main = isinstance(first, SystemMessage) and first.text.startswith("You are the main")
        if main and any(isinstance(message, ToolMessage) for message in messages):
            raise error
        return written.respond(messages)

    return ScriptedChatModel(respond=respond, answer=lambda messages: {})


@pytest.mark.usefixtures("skill_copy")
@pytest.mark.parametrize(
    ("error", "status", "exit_code"),
    [
        (UsageLimitError("usage limit reached"), RunStatus.STOPPED, 130),
        (ModelCallError("API call failed: main"), RunStatus.FAILED, 1),
    ],
)
def test_a_run_that_kept_its_audit_names_a_new_run_and_not_the_resume_command(
    muninn_home: Path, tmp_path: Path, error: Exception, status: RunStatus, exit_code: int
) -> None:
    started = start(muninn_home, tmp_path, stopping_after_the_output(error))

    [run] = LocalRunStore(muninn_home).list_runs()
    assert (run.status, started.exit_code) == (status, exit_code), started.output
    assert started.output.splitlines()[-1] == (
        "The audit kept its result as incomplete, and a resume would erase it. "
        "Start a new run for a full audit."
    )
    assert "Resume with" not in started.output
