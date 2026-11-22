from pathlib import Path

import pytest
from typer.testing import CliRunner

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import provider_for
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.results import RESULT_SCHEMAS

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


def test_a_tool_in_the_muninn_home_is_found_and_the_run_is_refused_before_a_model_is_called(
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
    assert "node noir: this version of muninn cannot run tool nodes yet" in " ".join(
        result.output.split()
    )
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
