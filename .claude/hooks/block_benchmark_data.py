"""PreToolUse hook: keep development agents away from the benchmark answers.

Claude Code sends the tool call as JSON on stdin. Exit code 2 blocks the call and shows stderr to
the agent. Any other exit code lets it through. A person or a non-development agent starts the
session with MUNINN_BENCHMARK_DATA=allow to turn the hook off, because a Bash call cannot change
the environment of the hook that judges it.

This is a guard against reading by accident or habit, not a sandbox. It reads paths and command
text, so a command that builds a path at run time (a script, a variable) gets through.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import sys
from pathlib import Path
from typing import Any

PROTECTED = ("dev", "holdout")
ALLOWED_UNDER_BENCHMARKS = ("scoring", "__init__.py")
OVERRIDE = "MUNINN_BENCHMARK_DATA"
BLOCKED_EXIT_CODE = 2

MESSAGE = (
    "Blocked: benchmarks/dev and benchmarks/holdout hold answer data that development agents "
    "must not read (decisions 0003 and 0010). Read tests/data/benchmark/FORMAT.md and the fake "
    "answer there instead. `muninn bench run` and `muninn bench report` stay available."
)

_TOKEN_SEPARATORS = re.compile(r"""[\s'"`;|&<>(),=]+""")
_BENCHMARKS = re.compile(r"(?<![\w.-])benchmarks(?:/.*)?$")
_READERS = re.compile(
    r"(?<![\w.-])(grep|egrep|fgrep|rg|ag|ack|find|tree|cat|head|tail|less|more|bat|cp|mv|rsync"
    r"|tar|zip|wc|sed|awk|xargs|jq|cd|pushd|du|strings|open|git)(?![\w.-])"
)
_RECURSIVE_LS = re.compile(r"(?<![\w.-])ls\s+(?:\S+\s+)*-\w*R")
_RECURSIVE = re.compile(
    r"(?<![\w.-])(?:(?:e|f)?grep\s+(?:\S+\s+)*(?:-\w*[rR]\w*|--recursive)\b"
    r"|(?:find|tree|du|ack)(?![\w.-]))"
)


def reaches_text(token: str) -> str | None:
    """Return "inside" for benchmarks/<not scoring>, "bare" for benchmarks itself, else None."""
    found = _BENCHMARKS.search(token)
    if found is None:
        return None
    parts = posixpath.normpath(found.group(0)).split("/")
    if parts[0] != "benchmarks":
        return None
    if len(parts) == 1:
        return "bare"
    return "inside" if parts[1] not in ALLOWED_UNDER_BENCHMARKS else None


def blocks_command(command: str, cwd: str, project_dir: Path) -> bool:
    tokens = [token for token in _TOKEN_SEPARATORS.split(command) if token]
    kinds = {reaches_text(token) for token in tokens}
    if "inside" in kinds:
        return True
    if "bare" in kinds and (_READERS.search(command) or _RECURSIVE_LS.search(command)):
        return True
    if blocks_path(".", cwd, project_dir, recursive=False):
        return True
    recursive = bool(_RECURSIVE.search(command) or _RECURSIVE_LS.search(command))
    return any(
        blocks_path(token, cwd, project_dir, recursive=recursive, ancestors=recursive)
        for token in tokens
        if "/" in token or token in (".", "..")
    )


def blocks_path(
    text: str, cwd: str, project_dir: Path, *, recursive: bool, ancestors: bool = False
) -> bool:
    joined = os.path.normpath(Path(cwd) / Path(text).expanduser())
    protected_root = project_dir / "benchmarks"
    for candidate in {joined, os.path.realpath(joined)}:
        path = Path(candidate)
        pairs = list(zip(path.parts, path.parts[1:]))  # noqa: B905
        if any(a == "benchmarks" and b in PROTECTED for a, b in pairs):
            return True
        if recursive and path == protected_root:
            return True
        if ancestors and protected_root.is_relative_to(path):
            return True
        inside = path.is_relative_to(protected_root) and path != protected_root
        if inside and path.relative_to(protected_root).parts[0] not in ALLOWED_UNDER_BENCHMARKS:
            return True
    return False


def blocks_tool(tool: str, arguments: dict[str, Any], cwd: str, project_dir: Path) -> bool:
    if tool == "Bash":
        return blocks_command(str(arguments.get("command", "")), cwd, project_dir)
    path = arguments.get("path") or arguments.get("file_path")
    if tool == "Read":
        return bool(path) and blocks_path(str(path), cwd, project_dir, recursive=False)
    if tool in ("Grep", "Glob"):
        pattern = arguments.get("glob" if tool == "Grep" else "pattern")
        texts = [str(pattern)] if pattern else []
        if path and pattern:
            texts.append(str(Path(str(path)) / str(pattern)))
        if path and blocks_path(str(path), cwd, project_dir, recursive=True):
            return True
        return any(reaches_text(text) == "inside" for text in texts)
    return False


def main() -> int:
    if os.environ.get(OVERRIDE) == "allow":
        return 0
    try:
        call = json.load(sys.stdin)
        tool = str(call["tool_name"])
        arguments = call.get("tool_input") or {}
        cwd = str(call.get("cwd") or Path.cwd())
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        sys.stderr.write(f"block_benchmark_data: unreadable hook input: {error}\n")
        return 1
    project_dir = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])
    if blocks_tool(tool, arguments, cwd, project_dir.resolve()):
        sys.stderr.write(MESSAGE + "\n")
        return BLOCKED_EXIT_CODE
    return 0


if __name__ == "__main__":
    sys.exit(main())
