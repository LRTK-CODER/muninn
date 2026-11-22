from pathlib import Path

import pytest
from typer.testing import CliRunner

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import FakeToolRunner, provider_for
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.flow import load_flow
from muninn.core.models import Run
from muninn.core.results import RESULT_SCHEMAS
from muninn.flow.runner import Engine
from sample_prices import sample_prices

runner = CliRunner()

DEFINITION = f"name: noir\nimage: noir:1@sha256:{'a' * 64}\nrun: [noir]\n"
TOOL_NODE = "nodes:\n  - id: noir\n    kind: tool\n    tool: noir\n"


@pytest.fixture(autouse=True)
def _demo_schemas(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, schema in SCHEMAS.items():
        monkeypatch.setitem(RESULT_SCHEMAS, name, schema)


def flow_with_tool_node(tmp_path: Path) -> Path:
    flow = write_flow(tmp_path / "flow")
    flow.write_text(
        flow.read_text(encoding="utf-8").replace("nodes:\n", TOOL_NODE), encoding="utf-8"
    )
    return flow


def test_a_run_with_a_tool_node_is_refused_without_a_container_runner_before_a_model_is_called(
    muninn_home: Path, tmp_path: Path
) -> None:
    store = LocalRunStore(muninn_home)
    create_project(store, tmp_path)
    (muninn_home / "tools").mkdir(parents=True)
    (muninn_home / "tools" / "noir.yaml").write_text(DEFINITION, encoding="utf-8")
    model = demo_model()

    result = runner.invoke(
        app,
        ["run", "start", "demo", "--flow", str(flow_with_tool_node(tmp_path))],
        obj={"model_provider": provider_for(model)},
    )

    assert result.exit_code == 1
    assert "tool noir cannot run: this build of muninn has no container runner yet" in " ".join(
        result.output.split()
    )
    assert "Traceback" not in result.output
    assert model.calls == []
    assert store.list_runs() == []


def test_a_flow_naming_a_tool_nobody_defined_is_a_load_error(
    muninn_home: Path, tmp_path: Path
) -> None:
    create_project(LocalRunStore(muninn_home), tmp_path)

    result = runner.invoke(
        app, ["run", "start", "demo", "--flow", str(flow_with_tool_node(tmp_path))]
    )

    assert result.exit_code == 1
    assert "nodes.0.tool: unknown tool 'noir'" in " ".join(result.output.split())


def run_with_tool_node(muninn_home: Path, tmp_path: Path, tool_runner: FakeToolRunner) -> Run:
    store = LocalRunStore(muninn_home)
    project = create_project(store, tmp_path)
    (muninn_home / "tools").mkdir(parents=True)
    (muninn_home / "tools" / "noir.yaml").write_text(DEFINITION, encoding="utf-8")
    flow = load_flow(flow_with_tool_node(tmp_path), SCHEMAS, tools_dir=muninn_home / "tools")
    with open_checkpointer(muninn_home) as saver:
        engine = Engine(
            store,
            provider_for(demo_model()),
            saver,
            SCHEMAS,
            tool_runner=tool_runner,
            prices=sample_prices(),
        )
        return engine.start(project, flow)


def test_rerun_from_a_tool_node_without_a_container_runner_is_an_error_and_starts_no_run(
    muninn_home: Path, tmp_path: Path
) -> None:
    started = run_with_tool_node(muninn_home, tmp_path, FakeToolRunner('{"endpoints": []}'))
    store = LocalRunStore(muninn_home)
    model = demo_model()

    result = runner.invoke(
        app,
        [
            "run",
            "rerun",
            started.id,
            "--from",
            "noir",
            "--flow",
            str(tmp_path / "flow" / "flow.yaml"),
        ],
        obj={"model_provider": provider_for(model)},
    )

    assert result.exit_code == 1
    assert "no container runner yet" in " ".join(result.output.split())
    assert "Traceback" not in result.output
    assert model.calls == []
    assert store.list_runs() == [started]
