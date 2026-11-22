import secrets
import subprocess
import time
from pathlib import Path

import pytest

from muninn.adapters.docker_runner import DockerToolRunner
from muninn.core.errors import ToolFailedError
from muninn.core.tool_definition import ToolDefinition
from muninn.core.tool_execution import tool_output

pytestmark = pytest.mark.docker

NOIR_IMAGE = (
    "ghcr.io/owasp-noir/noir:1.5.0"
    "@sha256:f78e6cea67cf71f08ddb13d6faf08e15c86e132eed671b9a7981328ae99fca54"
)
EXAMPLE_APP = Path(__file__).resolve().parents[1] / "data" / "tool_example_app"


def make_tool(*run: str) -> ToolDefinition:
    return ToolDefinition(name="example", image=NOIR_IMAGE, run=list(run))


def containers_labelled(run_id: str) -> list[str]:
    listed = subprocess.run(  # noqa: S603
        ["docker", "ps", "--all", "--quiet", "--filter", f"label=muninn.run={run_id}"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    )
    return listed.stdout.split()


def image_id() -> str:
    shown = subprocess.run(  # noqa: S603
        ["docker", "image", "inspect", "--format", "{{.Id}}", NOIR_IMAGE],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    )
    return shown.stdout.strip()


@pytest.fixture(scope="module", autouse=True)
def noir_image() -> None:
    DockerToolRunner().prepare(make_tool("noir"))


@pytest.fixture
def run_id() -> str:
    return f"test-{secrets.token_hex(6)}"


def test_noir_returns_the_endpoints_of_the_example_app(run_id: str) -> None:
    noir = make_tool(
        "noir",
        "scan",
        "--base-path",
        "{source}",
        "--format",
        "json",
        "--no-log",
        "--no-color",
        "--no-spinner",
    )
    execution = DockerToolRunner().run(noir, EXAMPLE_APP, run_id, "noir")

    assert execution.exit_code == 0
    assert execution.problem is None
    assert execution.image_id == image_id()
    output = tool_output(noir, execution).output
    assert isinstance(output, dict)
    found = {(endpoint["method"], endpoint["url"]) for endpoint in output["endpoints"]}
    assert found == {("GET", "/books"), ("GET", "/books/:id"), ("POST", "/login")}
    assert containers_labelled(run_id) == []


def test_a_command_that_writes_to_the_source_fails(run_id: str, tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    tool = make_tool("sh", "-c", "echo changed > {source}/new.txt")

    execution = DockerToolRunner().run(tool, source, run_id, "writer")

    assert execution.exit_code not in (0, None)
    assert "Read-only file system" in execution.stderr
    assert list(source.iterdir()) == []
    with pytest.raises(ToolFailedError):
        tool_output(tool, execution)


def test_a_command_that_sleeps_past_the_limit_is_killed_and_leaves_no_container(
    run_id: str, tmp_path: Path
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    tool = make_tool("sh", "-c", "sleep 120")

    started = time.monotonic()
    execution = DockerToolRunner(time_limit_seconds=3).run(tool, source, run_id, "sleeper")

    assert time.monotonic() - started < 60
    assert execution.exit_code is None
    assert execution.problem is not None
    assert "time limit" in execution.problem
    assert containers_labelled(run_id) == []
    with pytest.raises(ToolFailedError, match="time limit"):
        tool_output(tool, execution)
