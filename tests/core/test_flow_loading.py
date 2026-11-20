from pathlib import Path
from typing import ClassVar

import pytest

from muninn.core.errors import FlowLoadError
from muninn.core.flow import BUNDLED_FLOWS, Flow, bundled_flow_names, load_flow, resolve_flow
from muninn.core.results import RESULT_SCHEMAS, NodeResult


class Summary(NodeResult):
    name: ClassVar[str] = "summary"
    version: ClassVar[int] = 1

    text: str


SCHEMAS: dict[str, type[NodeResult]] = {**RESULT_SCHEMAS, "summary": Summary}

VALID = """\
name: demo
model: codex:gpt-5.6-sol
nodes:
  - id: endpoints
    kind: agent
    prompt: prompts/endpoints.md
    tools: [list_files, read_file, grep]
    output: endpoint-auth
  - id: report
    kind: agent
    prompt: prompts/endpoints.md
    model: anthropic:claude-sonnet
    output: summary
"""


@pytest.fixture
def flow_file(tmp_path: Path) -> Path:
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "endpoints.md").write_text("Find endpoints.\n", encoding="utf-8")
    path = tmp_path / "flow.yaml"
    path.write_text(VALID, encoding="utf-8")
    return path


def rewrite(path: Path, old: str, new: str) -> Path:
    path.write_text(VALID.replace(old, new), encoding="utf-8")
    return path


def test_a_valid_flow_loads_with_its_prompts_inlined(flow_file: Path) -> None:
    flow = load_flow(flow_file, SCHEMAS)

    assert flow.name == "demo"
    assert [node.id for node in flow.nodes] == ["endpoints", "report"]
    assert flow.agent_nodes[0].prompt == "Find endpoints.\n"
    assert flow.agent_nodes[0].tools == ["list_files", "read_file", "grep"]
    assert str(flow.model_for(flow.agent_nodes[0])) == "codex:gpt-5.6-sol"
    assert str(flow.model_for(flow.agent_nodes[1])) == "anthropic:claude-sonnet"


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("name: demo", "name: demo\ncolour: red", "colour: Extra inputs are not permitted"),
        (
            "    kind: agent\n    prompt: prompts/endpoints.md\n    tools",
            "    kind: agent\n    pront: x\n    prompt: prompts/endpoints.md\n    tools",
            "nodes.0.agent.pront",
        ),
        ("kind: agent", "kind: tool", "nodes.0.tool.tool"),
        ("id: report", "id: endpoints", "duplicate node id 'endpoints'"),
        ("id: report", "id: Report", "nodes.1.agent.id"),
        ("codex:gpt-5.6-sol", "gpt-5.6-sol", "provider:model"),
        ("codex:gpt-5.6-sol", "gemini:pro", "provider:model"),
        ("anthropic:claude-sonnet", "off", "nodes.1.agent.model"),
        ("tools: [list_files, read_file, grep]", "tools: [rm]", "nodes.0.agent.tools.0"),
        ("output: summary", "output: nope", "unknown result schema 'nope'"),
        ("prompts/endpoints.md\n    model", "prompts/missing.md\n    model", "nodes.1.prompt"),
    ],
)
def test_a_bad_flow_is_rejected_with_the_field_path(
    flow_file: Path, old: str, new: str, expected: str
) -> None:
    rewrite(flow_file, old, new)

    with pytest.raises(FlowLoadError, match=expected):
        load_flow(flow_file, SCHEMAS)


def test_a_yaml_syntax_error_is_a_load_error(flow_file: Path) -> None:
    flow_file.write_text("name: [unclosed\n", encoding="utf-8")

    with pytest.raises(FlowLoadError, match="cannot read flow"):
        load_flow(flow_file, SCHEMAS)


def test_a_missing_flow_file_is_a_load_error(tmp_path: Path) -> None:
    with pytest.raises(FlowLoadError, match="cannot read flow"):
        load_flow(tmp_path / "none.yaml", SCHEMAS)


def test_the_default_registry_knows_the_benchmark_schema(flow_file: Path) -> None:
    rewrite(flow_file, "output: summary", "output: endpoint-auth")

    flow = load_flow(flow_file)

    assert [node.output for node in flow.agent_nodes] == ["endpoint-auth", "endpoint-auth"]


def test_a_flow_needs_at_least_one_node(tmp_path: Path) -> None:
    path = tmp_path / "flow.yaml"
    path.write_text("name: demo\nmodel: codex:m\nnodes: []\n", encoding="utf-8")

    with pytest.raises(FlowLoadError, match="nodes: List should have at least 1 item"):
        load_flow(path, SCHEMAS)


def test_the_bundled_auth_flow_loads_with_the_default_registry() -> None:
    flow = load_flow(resolve_flow("auth"))

    assert flow.name == "auth"
    assert [(node.id, node.output) for node in flow.agent_nodes] == [
        ("endpoints", "endpoints"),
        ("auth", "endpoint-auth"),
        ("report", "report"),
    ]
    assert str(flow.model_for(flow.agent_nodes[0])) == "codex:gpt-6-luna"
    assert RESULT_SCHEMAS[flow.agent_nodes[0].output].schema_id() == "endpoints/2"
    assert all(node.prompt.strip() for node in flow.agent_nodes)


def test_the_bundled_scan_flow_reports_each_finding_and_shares_the_auth_prompts() -> None:
    scan = load_flow(resolve_flow("scan"))
    auth = load_flow(resolve_flow("auth"))

    assert scan.name == "scan"
    assert [(node.id, node.output) for node in scan.agent_nodes] == [
        ("endpoints", "endpoints"),
        ("auth", "endpoint-auth"),
        ("vulnerabilities", "findings"),
        ("report", "finding-reports"),
    ]
    assert scan.agent_nodes[3].tools == ["list_files", "read_file", "grep"]
    assert all(str(scan.model_for(node)) == "codex:gpt-6-luna" for node in scan.agent_nodes)
    assert scan.agent_nodes[0].prompt == auth.agent_nodes[0].prompt
    assert scan.agent_nodes[1].prompt == auth.agent_nodes[1].prompt
    assert all(node.prompt.strip() for node in scan.agent_nodes)


def test_the_bundled_detect_flow_has_the_detection_nodes_of_the_scan_flow() -> None:
    detect = load_flow(resolve_flow("detect"))
    scan = load_flow(resolve_flow("scan"))

    assert detect.name == "detect"
    assert [(node.id, node.output) for node in detect.agent_nodes] == [
        ("endpoints", "endpoints"),
        ("auth", "endpoint-auth"),
        ("vulnerabilities", "findings"),
    ]
    assert detect.model == scan.model
    assert detect.nodes == scan.nodes[: len(detect.nodes)]


def test_every_node_of_every_bundled_flow_runs_one_pass() -> None:
    repeats = {
        (name, node.id): node.repeat
        for name in bundled_flow_names()
        for node in load_flow(resolve_flow(name)).agent_nodes
    }

    assert {key for key, repeat in repeats.items() if repeat != 1} == set()


def test_repeat_gives_the_detect_and_scan_flows_more_passes_of_the_vulnerabilities_node() -> None:
    for name in ("detect", "scan"):
        flow = load_flow(resolve_flow(name), repeat=2)

        assert {node.id: node.repeat for node in flow.agent_nodes if node.repeat != 1} == {
            "vulnerabilities": 2
        }


def test_every_bundled_flow_loads() -> None:
    for name in bundled_flow_names():
        load_flow(BUNDLED_FLOWS / name / "flow.yaml")


def test_a_file_path_wins_over_a_bundled_name(
    flow_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(flow_file.parent)
    (flow_file.parent / "auth").write_text("name: mine\n", encoding="utf-8")

    assert resolve_flow("auth") == (flow_file.parent / "auth").resolve()
    assert resolve_flow(str(flow_file)) == flow_file.resolve()


def test_an_unknown_flow_reference_lists_the_bundled_names(tmp_path: Path) -> None:
    with pytest.raises(FlowLoadError, match="not a flow file or a bundled flow; bundled: auth"):
        resolve_flow(str(tmp_path / "none.yaml"))


def test_the_bundled_detect_controls_flow_adds_the_controls_node_to_the_detect_flow() -> None:
    controls = load_flow(resolve_flow("detect-controls"))
    detect = load_flow(resolve_flow("detect"))

    assert controls.name == "detect-controls"
    assert [(node.id, node.output) for node in controls.agent_nodes] == [
        ("endpoints", "endpoints"),
        ("auth", "endpoint-auth"),
        ("controls", "endpoint-controls"),
        ("vulnerabilities", "findings"),
    ]
    assert controls.nodes[:2] == detect.nodes[:2]
    assert controls.model == detect.model
    assert all(node.prompt.strip() for node in controls.agent_nodes)


def test_the_bundled_authorize_flow_stops_at_the_controls_node() -> None:
    authorize = load_flow(resolve_flow("authorize"))
    controls = load_flow(resolve_flow("detect-controls"))

    assert authorize.name == "authorize"
    assert [(node.id, node.output) for node in authorize.agent_nodes] == [
        ("endpoints", "endpoints"),
        ("auth", "endpoint-auth"),
        ("controls", "endpoint-controls"),
    ]
    assert authorize.nodes == controls.nodes[:3]
    assert authorize.model == controls.model
    assert all(node.prompt.strip() for node in authorize.agent_nodes)


@pytest.mark.parametrize("repeat", [0, 6, -1, "twice"])
def test_a_repeat_outside_one_to_five_is_rejected(flow_file: Path, repeat: object) -> None:
    rewrite(
        flow_file, "    output: endpoint-auth\n", f"    output: findings\n    repeat: {repeat}\n"
    )

    with pytest.raises(FlowLoadError, match=r"nodes\.0\.agent\.repeat"):
        load_flow(flow_file, SCHEMAS)


def test_a_findings_node_can_repeat(flow_file: Path) -> None:
    rewrite(flow_file, "    output: endpoint-auth\n", "    output: findings\n    repeat: 2\n")

    flow = load_flow(flow_file, SCHEMAS)

    assert [node.repeat for node in flow.agent_nodes] == [2, 1]


def test_a_node_whose_output_cannot_merge_passes_cannot_repeat(flow_file: Path) -> None:
    rewrite(flow_file, "    output: summary\n", "    output: summary\n    repeat: 2\n")

    with pytest.raises(FlowLoadError, match=r"nodes\.1\.repeat.*'report'.*'summary'"):
        load_flow(flow_file, SCHEMAS)


def test_a_flow_that_does_not_repeat_dumps_without_the_key_and_loads_back(
    flow_file: Path,
) -> None:
    flow = load_flow(flow_file, SCHEMAS)

    text = flow.model_dump_json(indent=2)

    assert "repeat" not in text
    assert Flow.model_validate_json(text) == flow


def test_a_repeat_above_one_is_stored_with_the_flow(flow_file: Path) -> None:
    rewrite(flow_file, "    output: endpoint-auth\n", "    output: findings\n    repeat: 3\n")

    flow = load_flow(flow_file, SCHEMAS)

    assert Flow.model_validate_json(flow.model_dump_json()).agent_nodes[0].repeat == 3


@pytest.mark.parametrize("repeat", ["true", "on", '"2"'])
def test_a_repeat_that_is_not_an_integer_is_rejected(flow_file: Path, repeat: str) -> None:
    rewrite(
        flow_file, "    output: endpoint-auth\n", f"    output: findings\n    repeat: {repeat}\n"
    )

    with pytest.raises(FlowLoadError, match=r"nodes\.0\.agent\.repeat"):
        load_flow(flow_file, SCHEMAS)


def test_with_repeat_changes_only_the_nodes_whose_results_can_merge(flow_file: Path) -> None:
    rewrite(flow_file, "    output: endpoint-auth\n", "    output: findings\n    repeat: 2\n")

    flow = load_flow(flow_file, SCHEMAS, repeat=4)

    assert [node.repeat for node in flow.agent_nodes] == [4, 1]


@pytest.mark.parametrize("repeat", [True, 2.5, 0, 6])
def test_a_repeat_override_that_is_not_an_integer_from_1_to_5_is_rejected(
    flow_file: Path, repeat: object
) -> None:
    rewrite(flow_file, "    output: endpoint-auth\n", "    output: findings\n")

    with pytest.raises(FlowLoadError, match="--repeat must be from 1 to 5"):
        load_flow(flow_file, SCHEMAS, repeat=repeat)  # type: ignore[arg-type]


def test_without_a_repeat_option_the_loaded_flow_is_the_flow_file() -> None:
    for name in bundled_flow_names():
        path = resolve_flow(name)
        assert load_flow(path, repeat=None) == load_flow(path)
    detect = load_flow(resolve_flow("detect"))
    assert [node.repeat for node in detect.agent_nodes if node.id == "vulnerabilities"] == [1]
