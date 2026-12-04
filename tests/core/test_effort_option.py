import json
import shutil
from pathlib import Path

import pytest
from test_audit_nodes import FLOW, write_flow

from demo import SCHEMAS
from muninn.core.errors import FlowLoadError
from muninn.core.flow import (
    BUNDLED_FLOWS,
    AgentNode,
    AuditNode,
    Flow,
    ModelSpec,
    bundled_flow_names,
    flow_differences,
    flow_digest,
    flow_text,
    load_flow,
)

AGENT_FLOW = """\
name: agents
model: codex:gpt-6-luna
nodes:
  - id: files
    kind: agent
    prompt: prompts/files.md
    output: files
"""


def write_agent_flow(directory: Path, extra: str = "") -> Path:
    (directory / "prompts").mkdir(parents=True)
    (directory / "prompts" / "files.md").write_text("Find the files.", encoding="utf-8")
    path = directory / "flow.yaml"
    path.write_text(AGENT_FLOW + extra, encoding="utf-8")
    return path


def only_node(flow: Flow) -> AuditNode:
    [node] = flow.nodes
    assert isinstance(node, AuditNode)
    return node


def test_a_model_spec_has_no_effort_unless_one_is_given() -> None:
    assert ModelSpec.parse("codex:gpt-6-luna").effort is None
    spec = ModelSpec.model_validate({"provider": "codex", "name": "gpt-6-luna", "effort": "high"})
    assert spec.effort == "high"


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh"])
def test_the_text_of_a_model_spec_does_not_show_its_effort(effort: str) -> None:
    spec = ModelSpec.model_validate({"provider": "codex", "name": "gpt-6-luna", "effort": effort})

    assert str(spec) == "codex:gpt-6-luna"


def test_an_audit_node_has_no_effort_unless_the_flow_gives_one(tmp_path: Path) -> None:
    flow = load_flow(write_flow(tmp_path / "flow"))

    assert only_node(flow).effort is None
    assert "effort" not in json.loads(flow_text(flow))["nodes"][0]


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh"])
def test_an_audit_node_loads_with_an_effort_and_the_stored_flow_keeps_it(
    tmp_path: Path, effort: str
) -> None:
    plain = load_flow(write_flow(tmp_path / "plain"))
    raised = load_flow(write_flow(tmp_path / "raised", FLOW + f"    effort: {effort}\n"))

    assert only_node(raised).effort == effort
    assert json.loads(flow_text(raised))["nodes"][0]["effort"] == effort
    assert Flow.model_validate_json(flow_text(raised)) == raised
    assert flow_digest(raised) != flow_digest(plain)
    [difference] = flow_differences(plain, raised)
    assert difference.startswith("audit: effort")


def test_an_audit_flow_without_effort_keeps_the_hash_of_the_bundled_audit_flow(
    tmp_path: Path,
) -> None:
    bundled = BUNDLED_FLOWS / "audit"
    copy = tmp_path / "copy"
    shutil.copytree(bundled, copy)
    text = (copy / "flow.yaml").read_text(encoding="utf-8")
    (copy / "with-effort.yaml").write_text(text + "    effort: high\n", encoding="utf-8")

    same = load_flow(copy / "flow.yaml")
    raised = load_flow(copy / "with-effort.yaml")

    assert flow_digest(same) == flow_digest(load_flow(bundled / "flow.yaml"))
    assert only_node(same).effort is None
    assert only_node(raised).effort == "high"
    assert flow_digest(raised) != flow_digest(same)


def test_no_bundled_flow_sets_an_effort() -> None:
    for name in bundled_flow_names():
        stored = json.loads(flow_text(load_flow(BUNDLED_FLOWS / name / "flow.yaml")))
        assert all("effort" not in node for node in stored["nodes"]), name


def test_an_agent_node_loads_with_an_effort_and_without_one_it_is_not_stored(
    tmp_path: Path,
) -> None:
    plain = load_flow(write_agent_flow(tmp_path / "plain"), SCHEMAS)
    raised = load_flow(write_agent_flow(tmp_path / "raised", "    effort: xhigh\n"), SCHEMAS)

    [plain_node] = plain.nodes
    [raised_node] = raised.nodes
    assert isinstance(plain_node, AgentNode)
    assert isinstance(raised_node, AgentNode)
    assert plain_node.effort is None
    assert raised_node.effort == "xhigh"
    assert "effort" not in json.loads(flow_text(plain))["nodes"][0]
    assert json.loads(flow_text(raised))["nodes"][0]["effort"] == "xhigh"
    assert flow_digest(raised) != flow_digest(plain)


@pytest.mark.parametrize("value", ["max", "HIGH", "none", "''", "1", "true", "[]"])
def test_an_unknown_effort_is_refused_at_load_naming_the_field_and_the_values(
    tmp_path: Path, value: str
) -> None:
    with pytest.raises(FlowLoadError) as refused:
        load_flow(write_flow(tmp_path / "flow", FLOW + f"    effort: {value}\n"))

    assert "nodes.0.effort" in str(refused.value)
    for allowed in ("low", "medium", "high", "xhigh"):
        assert allowed in str(refused.value)


def test_an_unknown_effort_on_an_agent_node_is_refused_at_load(tmp_path: Path) -> None:
    with pytest.raises(FlowLoadError, match=r"nodes\.0\.effort"):
        load_flow(write_agent_flow(tmp_path / "flow", "    effort: max\n"), SCHEMAS)
