import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from demo import demo_model
from fakes import provider_for
from muninn.adapters.checkpoints import open_checkpointer
from muninn.adapters.docker_runner import DockerToolRunner
from muninn.adapters.run_store import LocalRunStore
from muninn.adapters.source_snapshot import snapshot_source
from muninn.core.flow import load_flow
from muninn.core.models import Project, RunStatus
from muninn.flow.runner import Engine
from sample_prices import sample_prices

pytestmark = pytest.mark.docker

EXAMPLE_APP = Path(__file__).resolve().parents[1] / "data" / "tool_example_app"
NOIR_ONLY = """\
name: noir-only
model: codex:gpt-6-luna
nodes:
  - id: noir
    kind: tool
    tool: noir
"""


def test_the_bundled_noir_node_lists_the_endpoints_of_the_example_app_without_asking_a_model(
    muninn_home: Path, tmp_path: Path
) -> None:
    store = LocalRunStore(muninn_home)
    project = Project(
        name="example",
        source=str(EXAMPLE_APP),
        source_snapshot=snapshot_source(EXAMPLE_APP, store.source_dir("example")),
        created_at=datetime.now(UTC),
    )
    store.add_project(project)
    flow_file = tmp_path / "flow.yaml"
    flow_file.write_text(NOIR_ONLY, encoding="utf-8")
    model = demo_model()

    with open_checkpointer(muninn_home) as saver:
        engine = Engine(
            store,
            provider_for(model),
            saver,
            tool_runner=DockerToolRunner(),
            prices=sample_prices(),
        )
        run = engine.start(project, load_flow(flow_file))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert model.calls == []
    result = store.read_node_result(run.id, "noir")
    assert result is not None
    assert result["schema"] == "tool-output/1"
    found = {(entry["method"], entry["url"]) for entry in result["output"]["endpoints"]}
    assert found == {("GET", "/books"), ("GET", "/books/:id"), ("POST", "/login")}
    execution = store.read_node_exec(run.id, "noir")
    assert execution is not None
    assert execution["exit_code"] == 0
    assert execution["image"].startswith("ghcr.io/owasp-noir/noir:1.5.0@sha256:")
    assert store.read_node_stderr(run.id, "noir") is not None
    folder = muninn_home / "projects" / "example" / "runs" / run.id / "nodes" / "noir"
    assert {path.name for path in folder.iterdir()} >= {"result.json", "exec.json", "stderr.log"}
    assert json.loads((folder / "result.json").read_text(encoding="utf-8")) == result
