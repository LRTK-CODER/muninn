import re
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import ScriptedChatModel, provider_for, text
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.models import NodeStatus, RunStatus
from muninn.core.results import RESULT_SCHEMAS

runner = CliRunner()

# With the sample price of the scripted model the demo flow's replies cost: a tool call $0.00012,
# a text reply $0.00011 and a structured answer $0.000013. The `list` node is 4 calls
# ($0.000363), `auth` 3 ($0.000243) and `report` 2 ($0.000123).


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


def invoke(model: ScriptedChatModel, *args: str) -> Result:
    return runner.invoke(app, ["run", *args], obj={"model_provider": provider_for(model)})


def start(flow: Path, model: ScriptedChatModel, *args: str) -> Result:
    return invoke(model, "start", "demo", "--flow", str(flow), *args)


def run_id_in(result: Result) -> str:
    match = re.search(r"Run (\d{8}-\d{6}-[0-9a-f]{4}):", result.output)
    assert match, result.output
    return match.group(1)


def test_start_with_a_budget_stops_the_run_before_the_call_that_would_follow_it(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    result = start(flow, model, "--budget", "0.0003")

    run_id = run_id_in(result)
    assert result.exit_code == 130
    assert f"Run {run_id}: stopped" in result.output
    assert re.search(
        r"Stopped because: budget of \$0\.0003 reached \(\$0\.00035 spent\)", result.output
    )
    assert "interrupted" not in result.output
    assert f"Resume with: muninn run resume {run_id}" in result.output
    assert model.calls == ["LIST"] * 3
    run = store.get_run(run_id)
    assert run.status is RunStatus.STOPPED
    assert run.stop_reason is not None
    assert run.stop_reason.startswith("budget of $0.0003")
    nodes = {n.node_id: n for n in store.list_node_runs(run_id)}
    assert nodes["list"].status is NodeStatus.FAILED
    assert nodes["list"].error == run.stop_reason


def test_resume_with_a_budget_gets_a_fresh_allowance(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    first = start(flow, model, "--budget", "0.00036")
    run_id = run_id_in(first)
    assert first.exit_code == 130
    assert model.calls == ["LIST"] * 4

    resumed = invoke(model, "resume", run_id, "--budget", "0.0004")

    assert resumed.exit_code == 0, resumed.output
    assert f"Run {run_id}: succeeded" in resumed.output


def test_resume_with_no_budget_runs_with_no_cap(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    run_id = run_id_in(start(flow, model, "--budget", "0.0003"))

    resumed = invoke(model, "resume", run_id)

    assert resumed.exit_code == 0, resumed.output
    assert f"Run {run_id}: succeeded" in resumed.output


@pytest.mark.parametrize("value", ["0", "-1", "-0.5", "abc", "nan", "inf"])
def test_a_budget_that_is_not_a_positive_number_is_rejected_before_anything_runs(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel, value: str
) -> None:
    result = start(flow, model, "--budget", value)

    assert result.exit_code != 0
    assert "Invalid value for '--budget'" in result.output
    assert store.list_runs() == []
    assert model.calls == []


def test_resume_and_rerun_reject_a_budget_of_zero(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    run_id = run_id_in(start(flow, model, "--budget", "0.0003"))
    model.calls.clear()

    resumed = invoke(model, "resume", run_id, "--budget", "0")
    rerun = invoke(model, "rerun", run_id, "--from", "list", "--flow", str(flow), "--budget", "0")

    assert resumed.exit_code != 0
    assert rerun.exit_code != 0
    assert "Invalid value for '--budget'" in resumed.output
    assert "Invalid value for '--budget'" in rerun.output
    assert model.calls == []
    assert len(store.list_runs()) == 1


def test_rerun_with_a_budget_stops_the_new_run(
    store: LocalRunStore, flow: Path, model: ScriptedChatModel
) -> None:
    source = run_id_in(start(flow, model))
    model.calls.clear()

    result = invoke(
        model, "rerun", source, "--from", "auth", "--flow", str(flow), "--budget", "0.0001"
    )

    new = run_id_in(result)
    assert result.exit_code == 130
    assert new != source
    assert model.calls == ["AUTH"]
    assert re.search(r"Stopped because: budget of \$0\.0001 reached", result.output)
    assert store.get_run(new).status is RunStatus.STOPPED
    assert store.get_run(source).status is RunStatus.SUCCEEDED


def test_a_budget_stops_a_repeating_node_before_its_next_pass(
    store: LocalRunStore, tmp_path: Path
) -> None:
    directory = tmp_path / "findings"
    (directory / "prompts").mkdir(parents=True)
    (directory / "prompts" / "vulnerabilities.md").write_text("VULNERABILITIES", encoding="utf-8")
    flow = directory / "flow.yaml"
    flow.write_text(
        "name: repeating\nmodel: codex:scripted\nnodes:\n"
        "  - id: vulnerabilities\n    kind: agent\n    prompt: prompts/vulnerabilities.md\n"
        "    output: findings\n    repeat: 3\n",
        encoding="utf-8",
    )
    model = ScriptedChatModel(
        respond=lambda messages: text("Looked."), answer=lambda messages: {"findings": []}
    )

    result = start(flow, model, "--budget", "0.00012")

    assert result.exit_code == 130
    assert model.calls == ["VULNERABILITIES"] * 2
    assert "budget of $0.00012 reached" in result.output
