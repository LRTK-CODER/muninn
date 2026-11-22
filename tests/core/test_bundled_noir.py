import re

import pytest

from muninn.core.flow import AgentNode, Flow, ToolNode, load_flow, resolve_flow

NOIR_IMAGE = (
    "ghcr.io/owasp-noir/noir:1.5.0"
    "@sha256:f78e6cea67cf71f08ddb13d6faf08e15c86e132eed671b9a7981328ae99fca54"
)
STATIC_TOOL_SECTION = re.compile(
    r"## The list from a static tool\n.*?(?=^## )", re.DOTALL | re.MULTILINE
)


def bundled(name: str) -> Flow:
    return load_flow(resolve_flow(name))


def agent_prompt(flow: Flow, node_id: str) -> str:
    [node] = [node for node in flow.agent_nodes if node.id == node_id]
    return node.prompt


def test_detect_noir_runs_noir_before_the_agent_nodes_of_detect() -> None:
    flow = bundled("detect-noir")

    assert [(node.id, node.kind) for node in flow.nodes] == [
        ("noir", "tool"),
        ("endpoints", "agent"),
        ("auth", "agent"),
        ("vulnerabilities", "agent"),
    ]


def test_the_noir_node_holds_the_pinned_image_without_network_and_scans_the_source_as_json() -> (
    None
):
    [noir] = [node for node in bundled("detect-noir").nodes if isinstance(node, ToolNode)]

    tool = noir.tool
    assert tool.name == "noir"
    assert tool.image == NOIR_IMAGE
    assert tool.network is False
    assert tool.run[0] == "noir"
    assert tool.run[tool.run.index("--base-path") + 1] == "{source}"
    assert tool.run[tool.run.index("--format") + 1] == "json"


def test_the_endpoints_prompt_of_detect_noir_is_the_auth_prompt_plus_the_static_tool_section() -> (
    None
):
    with_list = agent_prompt(bundled("detect-noir"), "endpoints")
    without_list, removed = STATIC_TOOL_SECTION.subn("", with_list)

    assert removed == 1
    assert without_list == agent_prompt(bundled("auth"), "endpoints")


@pytest.mark.parametrize("node_id", ["auth", "vulnerabilities"])
def test_the_other_agent_nodes_of_detect_noir_are_those_of_detect(node_id: str) -> None:
    detect, with_noir = bundled("detect"), bundled("detect-noir")

    [expected] = [node for node in detect.nodes if node.id == node_id]
    [found] = [node for node in with_noir.nodes if node.id == node_id]
    assert isinstance(found, AgentNode)
    assert found == expected
    assert with_noir.model == detect.model
