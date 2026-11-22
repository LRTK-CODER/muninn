import os
import secrets
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO

from muninn.core.errors import ToolFailedError, ToolUnavailableError
from muninn.core.tool_definition import ToolDefinition
from muninn.core.tool_execution import ToolExecution

TIME_LIMIT_SECONDS = 600.0
STDOUT_CAP_BYTES = 16 * 1024 * 1024
STDERR_CAP_BYTES = 1024 * 1024
DOCKER = "docker"
CONTAINER_SOURCE = "/src"
CHILD_ENVIRONMENT_NAMES = ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG")

_CHECK_SECONDS = 30.0
_PULL_SECONDS = 900.0
CLEANUP_SECONDS = 30.0
_KILL_SECONDS = 10.0
_POLL_SECONDS = 0.05
_READ_CHUNK_BYTES = 64 * 1024
# `--mount` reads its value as CSV, so these characters would start another field.
_MOUNT_UNSAFE_CHARACTERS = frozenset(',"\n\r')


def docker_run_args(
    tool: ToolDefinition, source: Path, name: str, run_id: str, user: tuple[int, int]
) -> list[str]:
    """The `docker run` command for one tool run.

    The options are fixed here and a tool definition cannot change them: no network unless the
    definition asks for it, a read-only root file system and source mount, no capabilities, and the
    host user.
    """
    source_text = str(source)
    if not source.is_absolute():
        raise ToolFailedError(f"the source path {source_text!r} must be absolute")
    if _MOUNT_UNSAFE_CHARACTERS.intersection(source_text):
        raise ToolFailedError(
            f"the source path {source_text!r} holds a comma, a double quote or a line break, "
            "which a Docker mount cannot take; move the project to a path without them"
        )
    program, *arguments = (argument.replace("{source}", CONTAINER_SOURCE) for argument in tool.run)
    return [
        DOCKER,
        "run",
        "--rm",
        "--pull",
        "never",
        "--name",
        name,
        "--label",
        f"muninn.run={run_id}",
        *([] if tool.network else ["--network", "none"]),
        "--read-only",
        "--tmpfs",
        "/tmp",  # noqa: S108
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        f"{user[0]}:{user[1]}",
        "--env",
        "HOME=/tmp",
        "--mount",
        f"type=bind,src={source_text},dst={CONTAINER_SOURCE},readonly",
        # Without this an image's own ENTRYPOINT would receive the whole command as arguments.
        "--entrypoint",
        program,
        tool.image,
        *arguments,
    ]


class _CappedReader:
    """Reads a pipe on a thread and keeps at most `cap` bytes of it."""

    def __init__(self, stream: IO[bytes] | None, cap: int) -> None:
        self.over_cap = False
        self._stream = stream
        self._cap = cap
        self._kept = bytearray()
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self) -> None:
        if self._stream is None:
            return
        # A buffered read waits for a full chunk, so a quiet tool would not trip the cap in time.
        with self._stream:
            while chunk := os.read(self._stream.fileno(), _READ_CHUNK_BYTES):
                room = self._cap - len(self._kept)
                self._kept += chunk[:room]
                if len(chunk) > room:
                    self.over_cap = True

    def join(self) -> None:
        self._thread.join()

    def text(self) -> str:
        return self._kept.decode("utf-8", errors="replace")


def _ignore_pull(image: str) -> None:
    pass


class DockerToolRunner:
    """Runs tool definitions by calling the `docker` command, on the engine it reaches."""

    def __init__(
        self,
        on_pull: Callable[[str], None] = _ignore_pull,
        time_limit_seconds: float = TIME_LIMIT_SECONDS,
        cleanup_seconds: float = CLEANUP_SECONDS,
        stdout_cap_bytes: int = STDOUT_CAP_BYTES,
        stderr_cap_bytes: int = STDERR_CAP_BYTES,
    ) -> None:
        self._on_pull = on_pull
        self._time_limit_seconds = time_limit_seconds
        self._cleanup_seconds = cleanup_seconds
        self._stdout_cap_bytes = stdout_cap_bytes
        self._stderr_cap_bytes = stderr_cap_bytes

    def prepare(self, tool: ToolDefinition) -> None:
        environment = _child_environment()
        if shutil.which(DOCKER, path=environment.get("PATH")) is None:
            raise ToolUnavailableError(
                f"Tool {tool.name} runs in a container, but the docker command is not on PATH. "
                "Install Docker and start it."
            )
        server = self._docker(["version", "--format", "{{.Server.Version}}"], _CHECK_SECONDS)
        if server is None or server.returncode != 0:
            raise ToolUnavailableError(
                f"Docker cannot be reached, so tool {tool.name} cannot run. Start Docker, or "
                f"check DOCKER_HOST and your docker context.{_detail(server)}"
            )
        if self._image_id(tool.image) is not None:
            return
        self._on_pull(tool.image)
        pulled = self._docker(["pull", tool.image], _PULL_SECONDS)
        if pulled is None or pulled.returncode != 0:
            raise ToolUnavailableError(
                f"Image {tool.image} of tool {tool.name} is not present and docker pull failed. "
                f"Check your network and the image name.{_detail(pulled)}"
            )

    def run(self, tool: ToolDefinition, source: Path, run_id: str, node_id: str) -> ToolExecution:
        argv = docker_run_args(
            tool,
            source.resolve(),
            f"muninn-{secrets.token_hex(8)}",
            run_id,
            (os.getuid(), os.getgid()),
        )
        name = argv[argv.index("--name") + 1]
        started = time.monotonic()
        try:
            process = subprocess.Popen(  # noqa: S603
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_child_environment(),
            )
        except OSError as error:
            raise ToolFailedError(f"tool {tool.name} could not start docker: {error}") from error
        stdout = _CappedReader(process.stdout, self._stdout_cap_bytes)
        stderr = _CappedReader(process.stderr, self._stderr_cap_bytes)
        try:
            problem, killed = self._wait(process, name, started, stdout, stderr)
        except KeyboardInterrupt:
            self._stop(process, name)
            raise
        seconds = time.monotonic() - started
        image_id = self._image_id(tool.image)
        if image_id is None:
            problem = _join(problem, f"the ID of image {tool.image} could not be read")
        return ToolExecution(
            argv=argv,
            image=tool.image,
            image_id=image_id or "",
            exit_code=None if killed else process.returncode,
            seconds=seconds,
            stdout=stdout.text(),
            stderr=stderr.text(),
            problem=problem,
        )

    def _wait(
        self,
        process: subprocess.Popen[bytes],
        name: str,
        started: float,
        stdout: _CappedReader,
        stderr: _CappedReader,
    ) -> tuple[str | None, bool]:
        """Wait for docker to exit. Returns the problem and whether muninn killed the run."""
        while True:
            try:
                process.wait(timeout=_POLL_SECONDS)
            except subprocess.TimeoutExpired:
                pass
            else:
                break
            problem = self._stop_reason(started, stdout, stderr)
            if problem is not None:
                if not self._stop(process, name):
                    problem = _join(
                        problem,
                        f"container {name} may still be running; "
                        f"remove it with: docker rm --force {name}",
                    )
                stdout.join()
                stderr.join()
                return problem, True
        stdout.join()
        stderr.join()
        return self._cap_problem(stdout, stderr), False

    def _stop_reason(
        self, started: float, stdout: _CappedReader, stderr: _CappedReader
    ) -> str | None:
        if time.monotonic() - started >= self._time_limit_seconds:
            return f"the tool ran past the time limit of {self._time_limit_seconds:g} seconds"
        return self._cap_problem(stdout, stderr)

    def _cap_problem(self, stdout: _CappedReader, stderr: _CappedReader) -> str | None:
        if stdout.over_cap:
            return f"stdout is over the cap of {self._stdout_cap_bytes} bytes"
        if stderr.over_cap:
            return f"stderr is over the cap of {self._stderr_cap_bytes} bytes"
        return None

    def _stop(self, process: subprocess.Popen[bytes], name: str) -> bool:
        """Kill the container within the cleanup time. Returns whether it is known to be gone."""
        deadline = time.monotonic() + self._cleanup_seconds
        # The container may not exist yet when the stop starts, so kill again until `docker run`,
        # which stays attached to the container, exits.
        while (left := deadline - time.monotonic()) > 0:
            self._docker(["kill", name], min(_KILL_SECONDS, left))
            try:
                process.wait(timeout=_POLL_SECONDS * 4)
            except subprocess.TimeoutExpired:
                continue
            break
        else:
            process.kill()
            process.wait()
        listed = self._docker(
            ["ps", "--all", "--quiet", "--filter", f"name=^{name}$"], _KILL_SECONDS
        )
        return listed is not None and listed.returncode == 0 and not listed.stdout.strip()

    def _image_id(self, image: str) -> str | None:
        result = self._docker(["image", "inspect", "--format", "{{.Id}}", image], _CHECK_SECONDS)
        if result is None or result.returncode != 0:
            return None
        return result.stdout.strip() or None

    def _docker(
        self, arguments: list[str], timeout_seconds: float
    ) -> subprocess.CompletedProcess[str] | None:
        try:
            return subprocess.run(  # noqa: S603
                [DOCKER, *arguments],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                env=_child_environment(),
                timeout=timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None


def _child_environment() -> dict[str, str]:
    return {name: os.environ[name] for name in CHILD_ENVIRONMENT_NAMES if name in os.environ}


def _join(problem: str | None, more: str) -> str:
    return more if problem is None else f"{problem}; {more}"


def _detail(result: subprocess.CompletedProcess[str] | None) -> str:
    if result is None:
        return ""
    lines = result.stderr.strip().splitlines()
    return f" docker said: {lines[-1]}" if lines else ""
