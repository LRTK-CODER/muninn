import json
import signal
import stat
import threading
import time
from pathlib import Path

import pytest

from muninn.adapters.docker_runner import DockerToolRunner, docker_run_args
from muninn.core.errors import ToolFailedError, ToolUnavailableError
from muninn.core.tool_definition import ToolDefinition

IMAGE = "example/tool:1.0@sha256:" + "0" * 64

FAKE_DOCKER = """#!/bin/sh
here=$(dirname "$0")
echo "$@" >> "$here/calls"
case "$1" in
  version)
    if [ -f "$here/server_down" ]; then
      echo "Cannot connect to the Docker daemon at unix:///nowhere" >&2
      exit 1
    fi
    echo 29.0.0
    ;;
  image)
    if [ -f "$here/image_missing" ]; then
      echo "Error: No such image" >&2
      exit 1
    fi
    echo sha256:abc123
    ;;
  pull)
    if [ -f "$here/pull_fails" ]; then
      echo "manifest unknown" >&2
      exit 1
    fi
    rm -f "$here/image_missing"
    ;;
  run)
    env > "$here/run_env"
    case "$(cat "$here/run_mode")" in
      json) printf '{"ok": true}'; echo "warning" >&2 ;;
      fail) echo "boom" >&2; exit 3 ;;
      flood) head -c 5000 /dev/zero | tr '\\0' x ;;
      flood_then_sleep)
        head -c 5000 /dev/zero | tr '\\0' x
        echo $$ > "$here/pid"
        exec sleep 30
        ;;
      sleep) echo $$ > "$here/pid"; exec sleep 30 ;;
      lose_image) touch "$here/image_missing"; printf '{}' ;;
    esac
    ;;
  kill)
    if [ -f "$here/kill_hangs" ]; then exec sleep 30; fi
    if [ -f "$here/kill_fails" ]; then echo "cannot kill" >&2; exit 1; fi
    kill "$(cat "$here/pid")"
    ;;
  ps)
    if [ -f "$here/kill_fails" ]; then echo deadbeef; fi
    ;;
esac
"""


class FakeDocker:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def set_mode(self, mode: str) -> None:
        (self.directory / "run_mode").write_text(mode)

    def touch(self, name: str) -> None:
        (self.directory / name).touch()

    def calls(self) -> list[list[str]]:
        path = self.directory / "calls"
        if not path.exists():
            return []
        return [line.split() for line in path.read_text().splitlines()]

    def child_environment(self) -> dict[str, str]:
        lines = (self.directory / "run_env").read_text().splitlines()
        return dict(line.split("=", 1) for line in lines)


@pytest.fixture
def fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
    directory = tmp_path / "bin"
    directory.mkdir()
    script = directory / "docker"
    script.write_text(FAKE_DOCKER)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{directory}:/usr/bin:/bin")
    fake = FakeDocker(directory)
    fake.set_mode("json")
    return fake


def make_tool(*run: str, network: bool = False) -> ToolDefinition:
    return ToolDefinition(
        name="example", image=IMAGE, run=list(run) or ["scan", "{source}"], network=network
    )


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "project" / "source"
    path.mkdir(parents=True)
    return path


def test_docker_run_args_are_the_fixed_security_options(source: Path) -> None:
    tool = make_tool("scan", "--path", "{source}", "--out={source}/x")

    argv = docker_run_args(tool, source, "muninn-abc", "run-1", (501, 20))

    assert argv == [
        "docker",
        "run",
        "--rm",
        "--pull",
        "never",
        "--name",
        "muninn-abc",
        "--label",
        "muninn.run=run-1",
        "--network",
        "none",
        "--read-only",
        "--tmpfs",
        "/tmp",  # noqa: S108
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        "501:20",
        "--env",
        "HOME=/tmp",
        "--mount",
        f"type=bind,src={source},dst=/src,readonly",
        IMAGE,
        "scan",
        "--path",
        "/src",
        "--out=/src/x",
    ]


def test_a_tool_that_asks_for_the_network_gets_it_and_nothing_else_changes(source: Path) -> None:
    offline = docker_run_args(make_tool(), source, "n", "r", (1, 2))
    online = docker_run_args(make_tool(network=True), source, "n", "r", (1, 2))

    assert "--network" in offline
    assert "--network" not in online
    assert [argument for argument in offline if argument not in ("--network", "none")] == online


@pytest.mark.parametrize("bad", ["a,b", 'a"b', "a\nb", "a\rb"])
def test_a_source_path_with_a_mount_separator_is_rejected(tmp_path: Path, bad: str) -> None:
    with pytest.raises(ToolFailedError, match="comma, a double quote or a line break"):
        docker_run_args(make_tool(), tmp_path / bad, "n", "r", (1, 2))


def test_a_rejected_source_path_starts_nothing(fake_docker: FakeDocker, tmp_path: Path) -> None:
    bad = tmp_path / "with,comma"
    bad.mkdir()

    with pytest.raises(ToolFailedError):
        DockerToolRunner().run(make_tool(), bad, "run-1", "node")

    assert fake_docker.calls() == []


def test_run_returns_what_the_tool_printed(fake_docker: FakeDocker, source: Path) -> None:
    execution = DockerToolRunner().run(make_tool(), source, "run-1", "node")

    assert execution.stdout == '{"ok": true}'
    assert execution.stderr == "warning\n"
    assert execution.exit_code == 0
    assert execution.problem is None
    assert execution.image == IMAGE
    assert execution.image_id == "sha256:abc123"
    assert execution.argv[:2] == ["docker", "run"]
    assert execution.seconds >= 0


def test_a_nonzero_exit_code_is_returned_not_raised(fake_docker: FakeDocker, source: Path) -> None:
    fake_docker.set_mode("fail")

    execution = DockerToolRunner().run(make_tool(), source, "run-1", "node")

    assert execution.exit_code == 3
    assert execution.stderr == "boom\n"
    assert execution.problem is None


def test_docker_gets_only_the_five_allowed_variables(
    fake_docker: FakeDocker, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", "/home/someone")
    monkeypatch.setenv("DOCKER_HOST", "unix:///elsewhere.sock")
    monkeypatch.setenv("DOCKER_CONTEXT", "desktop")
    monkeypatch.setenv("DOCKER_CONFIG", "/home/someone/.docker")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setenv("DOCKER_TLS_VERIFY", "1")

    DockerToolRunner().run(make_tool(), source, "run-1", "node")

    seen = fake_docker.child_environment()
    assert seen["DOCKER_HOST"] == "unix:///elsewhere.sock"
    assert seen["DOCKER_CONTEXT"] == "desktop"
    assert seen["DOCKER_CONFIG"] == "/home/someone/.docker"
    assert seen["HOME"] == "/home/someone"
    shell_added = {"PWD", "SHLVL", "_", "OLDPWD"}
    assert set(seen) - shell_added == {
        "PATH",
        "HOME",
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_CONFIG",
    }


def test_a_run_past_the_time_limit_is_killed_by_name(fake_docker: FakeDocker, source: Path) -> None:
    fake_docker.set_mode("sleep")

    execution = DockerToolRunner(time_limit_seconds=0.5).run(make_tool(), source, "run-1", "n")

    assert execution.exit_code is None
    assert execution.problem is not None
    assert "time limit" in execution.problem
    assert execution.seconds < 20
    name = execution.argv[execution.argv.index("--name") + 1]
    assert ["kill", name] in fake_docker.calls()


def test_stdout_over_the_cap_is_cut_and_reported(fake_docker: FakeDocker, source: Path) -> None:
    fake_docker.set_mode("flood")

    execution = DockerToolRunner(stdout_cap_bytes=1000).run(make_tool(), source, "run-1", "n")

    assert len(execution.stdout) == 1000
    assert execution.problem is not None
    assert "stdout" in execution.problem
    assert execution.exit_code == 0


def test_output_over_the_cap_while_the_tool_still_runs_kills_it(
    fake_docker: FakeDocker, source: Path
) -> None:
    fake_docker.set_mode("flood_then_sleep")

    execution = DockerToolRunner(stdout_cap_bytes=1000).run(make_tool(), source, "run-1", "n")

    assert execution.exit_code is None
    assert execution.problem is not None
    assert "stdout" in execution.problem
    assert len(execution.stdout) == 1000
    assert any(call[0] == "kill" for call in fake_docker.calls())


def test_stderr_over_the_cap_is_reported(fake_docker: FakeDocker, source: Path) -> None:
    execution = DockerToolRunner(stderr_cap_bytes=3).run(make_tool(), source, "run-1", "n")

    assert execution.stderr == "war"
    assert execution.problem is not None
    assert "stderr" in execution.problem


def test_an_unreadable_image_id_is_a_problem(fake_docker: FakeDocker, source: Path) -> None:
    fake_docker.set_mode("lose_image")

    execution = DockerToolRunner().run(make_tool(), source, "run-1", "n")

    assert execution.image_id == ""
    assert execution.problem is not None
    assert "image" in execution.problem
    assert execution.exit_code == 0


def test_prepare_passes_when_the_image_is_present(fake_docker: FakeDocker) -> None:
    pulled: list[str] = []

    DockerToolRunner(on_pull=pulled.append).prepare(make_tool())

    assert pulled == []
    assert not any(call[0] == "pull" for call in fake_docker.calls())


def test_prepare_pulls_a_missing_image_and_says_so(fake_docker: FakeDocker) -> None:
    fake_docker.touch("image_missing")
    pulled: list[str] = []

    DockerToolRunner(on_pull=pulled.append).prepare(make_tool())

    assert pulled == [IMAGE]
    assert ["pull", IMAGE] in fake_docker.calls()


def test_prepare_fails_when_the_pull_fails(fake_docker: FakeDocker) -> None:
    fake_docker.touch("image_missing")
    fake_docker.touch("pull_fails")

    with pytest.raises(ToolUnavailableError, match="docker pull failed") as raised:
        DockerToolRunner().prepare(make_tool())

    assert "manifest unknown" in str(raised.value)


def test_prepare_fails_when_the_docker_command_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))

    with pytest.raises(ToolUnavailableError, match="docker command is not on PATH"):
        DockerToolRunner().prepare(make_tool())


def test_prepare_says_docker_cannot_be_reached_when_the_server_does_not_answer(
    fake_docker: FakeDocker,
) -> None:
    fake_docker.touch("server_down")

    with pytest.raises(ToolUnavailableError, match="Docker cannot be reached") as raised:
        DockerToolRunner().prepare(make_tool())

    assert "Cannot connect to the Docker daemon" in str(raised.value)
    assert json.dumps(fake_docker.calls()).count("pull") == 0


def test_an_interrupt_kills_the_container_and_is_raised_again(
    fake_docker: FakeDocker, source: Path
) -> None:
    fake_docker.set_mode("sleep")
    timer = threading.Timer(0.5, signal.raise_signal, [signal.SIGINT])

    timer.start()
    with pytest.raises(KeyboardInterrupt):
        DockerToolRunner().run(make_tool(), source, "run-1", "n")
    timer.join()

    assert any(call[0] == "kill" and call[1].startswith("muninn-") for call in fake_docker.calls())


def test_a_container_that_cannot_be_killed_is_reported_by_name(
    fake_docker: FakeDocker, source: Path
) -> None:
    fake_docker.set_mode("sleep")
    fake_docker.touch("kill_fails")

    runner = DockerToolRunner(time_limit_seconds=0.3, cleanup_seconds=1.0)
    execution = runner.run(make_tool(), source, "run-1", "n")

    name = execution.argv[execution.argv.index("--name") + 1]
    assert execution.exit_code is None
    assert execution.problem is not None
    assert f"docker rm --force {name}" in execution.problem


def test_cleanup_gives_up_when_docker_does_not_answer(
    fake_docker: FakeDocker, source: Path
) -> None:
    fake_docker.set_mode("sleep")
    fake_docker.touch("kill_hangs")

    started = time.monotonic()
    runner = DockerToolRunner(time_limit_seconds=0.3, cleanup_seconds=1.0)
    execution = runner.run(make_tool(), source, "run-1", "n")

    assert time.monotonic() - started < 15
    assert execution.exit_code is None
