import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from muninn.core.checks import check_result
from muninn.core.errors import FlowLoadError, ToolFailedError
from muninn.core.flow import (
    Flow,
    ToolNode,
    flow_differences,
    flow_digest,
    flow_text,
    load_flow,
    rerun_flow,
)
from muninn.core.results import RESULT_SCHEMAS, ToolOutput, parse_result
from muninn.core.tool_definition import ToolDefinition, load_tool
from muninn.core.tool_execution import ToolExecution, tool_output

HEX_A = "a" * 64
HEX_B = "b" * 64

DEFINITION = f"""\
name: scanner
image: ghcr.io/owasp-scanner/scanner:1.5.0@sha256:{HEX_A}
run: [scanner, scan, --base-path, "{{source}}", --format, json]
output: stdout-json
"""

FLOW = """\
name: with-tool
model: codex:gpt-6-luna
nodes:
  - id: scanner
    kind: tool
    tool: scanner
  - id: vulnerabilities
    kind: agent
    prompt: vulnerabilities.md
    output: findings
"""


@pytest.fixture
def user_tools(tmp_path: Path) -> Path:
    directory = tmp_path / "user-tools"
    directory.mkdir()
    (directory / "scanner.yaml").write_text(DEFINITION, encoding="utf-8")
    return directory


@pytest.fixture
def flow_file(tmp_path: Path) -> Path:
    directory = tmp_path / "flow"
    directory.mkdir()
    (directory / "vulnerabilities.md").write_text("Find vulnerabilities.\n", encoding="utf-8")
    path = directory / "flow.yaml"
    path.write_text(FLOW, encoding="utf-8")
    return path


def scanner() -> ToolDefinition:
    return ToolDefinition.model_validate(
        {"name": "scanner", "image": f"scanner:1@sha256:{HEX_A}", "run": ["scanner"]}
    )


def test_a_flow_with_a_tool_node_loads_and_stores_the_image_and_the_command(
    flow_file: Path, user_tools: Path
) -> None:
    flow = load_flow(flow_file, tools_dir=user_tools)

    node = flow.nodes[0]
    assert isinstance(node, ToolNode)
    assert node.tool.name == "scanner"
    text = flow_text(flow)
    assert f"ghcr.io/owasp-scanner/scanner:1.5.0@sha256:{HEX_A}" in text
    assert '"{source}"' in text
    assert Flow.model_validate_json(text) == flow


def test_changing_the_image_of_a_definition_changes_the_flow_hash(
    flow_file: Path, user_tools: Path
) -> None:
    before = flow_digest(load_flow(flow_file, tools_dir=user_tools))
    (user_tools / "scanner.yaml").write_text(DEFINITION.replace(HEX_A, HEX_B), encoding="utf-8")

    after = flow_digest(load_flow(flow_file, tools_dir=user_tools))

    assert after != before


@pytest.mark.parametrize(
    ("definition", "field"),
    [
        ("name: scanner\nimage: n:1@sha256:{A}\nrun: [scanner]\ncolour: red\n", "colour"),
        ("name: scanner\nrun: [scanner]\n", "image"),
        ("name: scanner\nimage: scanner:1\nrun: [scanner]\n", "image"),
        ("name: scanner\nimage: n:1@sha256:{A63}\nrun: [scanner]\n", "image"),
        ("name: scanner\nimage: n:1@sha256:{A}\nrun: []\n", "run"),
        ("name: scanner\nimage: n:1@sha256:{A}\nrun: [scanner, '']\n", "run"),
        ("name: scanner\nimage: n:1@sha256:{A}\nrun: [scanner]\nnetwork: maybe\n", "network"),
        ("name: scanner\nimage: n:1@sha256:{A}\nrun: [scanner]\noutput: files\n", "output"),
        ("name: scanner\nimage: n:1@sha256:{A}\n", "run"),
    ],
)
def test_a_bad_definition_is_a_load_error_that_names_the_field(
    flow_file: Path, user_tools: Path, definition: str, field: str
) -> None:
    text = definition.replace("{A63}", HEX_A[:63]).replace("{A}", HEX_A)
    (user_tools / "scanner.yaml").write_text(text, encoding="utf-8")

    with pytest.raises(FlowLoadError, match=rf"scanner\.yaml\n(.*\n)*  {field}: "):
        load_flow(flow_file, tools_dir=user_tools)


def test_a_flow_naming_an_unknown_tool_is_a_load_error(flow_file: Path, tmp_path: Path) -> None:
    with pytest.raises(FlowLoadError, match=r"nodes\.0\.tool: unknown tool 'scanner'"):
        load_flow(flow_file, tools_dir=tmp_path / "nowhere")


def test_a_tool_defined_in_the_user_folder_and_in_muninn_is_a_load_error(
    tmp_path: Path, user_tools: Path
) -> None:
    bundled = tmp_path / "bundled"
    bundled.mkdir()
    (bundled / "scanner.yaml").write_text(DEFINITION, encoding="utf-8")

    with pytest.raises(FlowLoadError, match="'scanner' is defined twice"):
        load_tool("scanner", user_tools, bundled)


def test_a_user_tool_named_like_the_noir_tool_muninn_bundles_is_a_load_error(
    tmp_path: Path,
) -> None:
    user_tools = tmp_path / "user-tools"
    user_tools.mkdir()
    (user_tools / "noir.yaml").write_text(
        DEFINITION.replace("name: scanner", "name: noir"), encoding="utf-8"
    )

    with pytest.raises(FlowLoadError, match="'noir' is defined twice"):
        load_tool("noir", user_tools)


def test_a_bundled_tool_is_found_when_the_user_folder_has_none(tmp_path: Path) -> None:
    bundled = tmp_path / "bundled"
    bundled.mkdir()
    (bundled / "scanner.yaml").write_text(DEFINITION, encoding="utf-8")

    assert load_tool("scanner", tmp_path / "absent", bundled).image.endswith(HEX_A)


def test_a_definition_whose_name_is_not_the_name_asked_for_is_a_load_error(
    flow_file: Path, user_tools: Path
) -> None:
    (user_tools / "scanner.yaml").write_text(
        DEFINITION.replace("name: scanner", "name: other"), encoding="utf-8"
    )

    with pytest.raises(FlowLoadError, match="name: is 'other', but the file is for tool 'scanner'"):
        load_flow(flow_file, tools_dir=user_tools)


@pytest.mark.parametrize("name", ["../scanner", "Scanner", "a/b", ""])
def test_a_tool_name_that_could_leave_the_tools_folder_is_rejected(
    tmp_path: Path, name: str
) -> None:
    with pytest.raises(FlowLoadError, match="tool name"):
        load_tool(name, tmp_path)


@pytest.mark.parametrize("key", ["repeat: 2", "model: codex:luna", "prompt: x.md", "output: files"])
def test_a_tool_node_cannot_carry_the_keys_of_an_agent_node(
    flow_file: Path, user_tools: Path, key: str
) -> None:
    name = key.split(":")[0]
    flow_file.write_text(
        FLOW.replace("    tool: scanner\n", f"    tool: scanner\n    {key}\n"), encoding="utf-8"
    )

    with pytest.raises(FlowLoadError, match=rf"nodes\.0\.{name}: Extra inputs"):
        load_flow(flow_file, tools_dir=user_tools)


def test_a_tool_node_without_a_tool_name_is_a_load_error(flow_file: Path, user_tools: Path) -> None:
    flow_file.write_text(FLOW.replace("    tool: scanner\n", ""), encoding="utf-8")

    with pytest.raises(FlowLoadError, match=r"nodes\.0\.tool: Field required"):
        load_flow(flow_file, tools_dir=user_tools)


def test_a_tool_node_cannot_hold_a_definition_in_the_flow_file(
    flow_file: Path, user_tools: Path
) -> None:
    flow_file.write_text(FLOW.replace("tool: scanner", "tool: {name: scanner}"), encoding="utf-8")

    with pytest.raises(FlowLoadError, match=r"nodes\.0\.tool: must be the name of a tool"):
        load_flow(flow_file, tools_dir=user_tools)


def test_repeat_changes_only_the_findings_node_and_skips_the_tool_node(
    flow_file: Path, user_tools: Path
) -> None:
    flow = load_flow(flow_file, tools_dir=user_tools, repeat=2)

    assert [(node.id, node.passes) for node in flow.nodes] == [
        ("scanner", 1),
        ("vulnerabilities", 2),
    ]
    assert "repeat" not in json.loads(flow_text(flow))["nodes"][0]


def test_repeat_on_a_flow_with_only_tool_nodes_finds_nothing_to_repeat(
    tmp_path: Path, user_tools: Path
) -> None:
    path = tmp_path / "only-tool.yaml"
    path.write_text(
        "name: only-tool\nmodel: codex:luna\n"
        "nodes:\n  - id: scanner\n    kind: tool\n    tool: scanner\n",
        encoding="utf-8",
    )

    with pytest.raises(FlowLoadError, match="--repeat needs a node"):
        load_flow(path, tools_dir=user_tools, repeat=2)


def test_flow_differences_show_a_changed_image_and_a_changed_kind(
    flow_file: Path, user_tools: Path
) -> None:
    old = load_flow(flow_file, tools_dir=user_tools)
    (user_tools / "scanner.yaml").write_text(DEFINITION.replace(HEX_A, HEX_B), encoding="utf-8")
    new = load_flow(flow_file, tools_dir=user_tools)

    assert flow_differences(old, new) == [
        f"scanner: tool: image ghcr.io/owasp-scanner/scanner:1.5.0@sha256:{HEX_A} -> "
        f"ghcr.io/owasp-scanner/scanner:1.5.0@sha256:{HEX_B}"
    ]
    saved = json.loads(flow_text(old))
    as_agent = Flow.model_validate(
        {
            **saved,
            "nodes": [
                {"id": "scanner", "kind": "agent", "prompt": "P", "output": "endpoints"},
                *saved["nodes"][1:],
            ],
        }
    )
    assert flow_differences(old, as_agent) == ["scanner: kind tool -> agent"]


def test_a_rerun_flow_records_the_tool_node_as_it_ran(flow_file: Path, user_tools: Path) -> None:
    saved = load_flow(flow_file, tools_dir=user_tools)
    (user_tools / "scanner.yaml").write_text(DEFINITION.replace(HEX_A, HEX_B), encoding="utf-8")
    new = load_flow(flow_file, tools_dir=user_tools)

    result = rerun_flow(saved, new, 1)

    assert result.nodes[0] == saved.nodes[0]
    assert flow_digest(result) != flow_digest(new)
    assert rerun_flow(saved, new, 0) == new


def execution(**changes: object) -> ToolExecution:
    fields: dict[str, object] = {
        "argv": ["docker", "run"],
        "image": "scanner:1",
        "image_id": "sha256:abc",
        "exit_code": 0,
        "seconds": 0.5,
        "stdout": '{"endpoints": [1, 2]}\n',
        "stderr": "",
        "problem": None,
    }
    return ToolExecution(**{**fields, **changes})  # type: ignore[arg-type]


def test_a_successful_run_gives_the_json_the_tool_printed() -> None:
    result = tool_output(scanner(), execution())

    assert result.to_json() == {
        "schema": "tool-output/1",
        "tool": "scanner",
        "output": {"endpoints": [1, 2]},
    }
    assert isinstance(parse_result(result.to_json()), ToolOutput)


@pytest.mark.parametrize("stdout", ["[1, 2]", '"text"', "7", "null"])
def test_any_one_json_value_is_a_tool_output(stdout: str) -> None:
    assert tool_output(scanner(), execution(stdout=stdout)).output == json.loads(stdout)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"exit_code": 2}, "exited with code 2"),
        ({"exit_code": None, "problem": "ran past 600 seconds"}, "ran past 600 seconds"),
        ({"problem": "stdout is over 16 MiB"}, "stdout is over 16 MiB"),
        ({"stdout": ""}, "exactly one JSON value"),
        ({"stdout": "not json"}, "exactly one JSON value"),
        ({"stdout": "{} {}"}, "exactly one JSON value"),
        ({"stdout": "NaN"}, "exactly one JSON value"),
        ({"stdout": "1e400"}, "exactly one JSON value"),
        ({"stdout": "[" * 300 + "]" * 300}, "cannot store"),
        ({"stdout": "[" * 200000 + "]" * 200000}, "cannot store"),
    ],
)
def test_a_run_that_cannot_be_used_fails_with_the_reason(
    changes: dict[str, object], reason: str
) -> None:
    with pytest.raises(ToolFailedError, match=reason):
        tool_output(scanner(), execution(**changes))


def test_tool_output_is_a_registered_schema_that_cannot_merge_passes_and_has_no_issues() -> None:
    result = tool_output(scanner(), execution())

    assert RESULT_SCHEMAS["tool-output"] is ToolOutput
    assert ToolOutput.merges_passes is False
    assert check_result(result, {}, lambda _path: None) == []


@pytest.mark.parametrize(
    "image",
    [
        f"scanner@sha256:{HEX_A}",
        f"not a docker ref:1@sha256:{HEX_A}",
        f"-v=/:/host:1@sha256:{HEX_A}",
        f"--privileged:1@sha256:{HEX_A}",
        f"Scanner:1@sha256:{HEX_A}",
        f"scanner:1@sha256:{HEX_A[:63]}",
    ],
)
def test_an_image_that_is_not_a_repository_a_tag_and_a_digest_is_rejected(image: str) -> None:
    with pytest.raises(ValidationError, match="image"):
        ToolDefinition.model_validate({"name": "scanner", "image": image, "run": ["scanner"]})


@pytest.mark.parametrize(
    "image",
    [
        f"scanner:1@sha256:{HEX_A}",
        f"ghcr.io/owasp-scanner/scanner:1.5.0@sha256:{HEX_A}",
        f"semgrep/semgrep:1.185.0@sha256:{HEX_A}",
        f"localhost:5000/team/tool_x:v1.2-rc@sha256:{HEX_A}",
    ],
)
def test_an_image_with_a_repository_a_tag_and_a_digest_is_accepted(image: str) -> None:
    definition = ToolDefinition.model_validate(
        {"name": "scanner", "image": image, "run": ["scanner"]}
    )

    assert definition.image == image


def test_flow_differences_keep_the_boundaries_of_the_command_arguments(
    flow_file: Path, user_tools: Path
) -> None:
    one = DEFINITION.replace(
        'run: [scanner, scan, --base-path, "{source}", --format, json]', "{RUN}"
    )
    assert "{RUN}" in one
    (user_tools / "scanner.yaml").write_text(
        one.replace("{RUN}", 'run: [scanner, --names, "a, b"]'), encoding="utf-8"
    )
    old = load_flow(flow_file, tools_dir=user_tools)
    (user_tools / "scanner.yaml").write_text(
        one.replace("{RUN}", "run: [scanner, --names, a, b]"), encoding="utf-8"
    )
    new = load_flow(flow_file, tools_dir=user_tools)

    assert flow_differences(old, new) == [
        'scanner: tool: run scanner, --names, "a, b" -> scanner, --names, a, b'
    ]


def test_a_tool_file_that_is_not_utf8_is_a_load_error(flow_file: Path, user_tools: Path) -> None:
    (user_tools / "scanner.yaml").write_bytes(b"name: scanner\nimage: \xff\xfe\n")

    with pytest.raises(FlowLoadError, match="cannot read tool definition"):
        load_flow(flow_file, tools_dir=user_tools)
