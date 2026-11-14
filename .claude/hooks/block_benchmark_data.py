"""PreToolUse hook: keep development agents away from the benchmark answers.

Claude Code sends the tool call as JSON on stdin. Exit code 2 blocks the call and shows stderr to
the agent. Any other exit code lets it through. A person or a non-development agent starts the
session with MUNINN_BENCHMARK_DATA=allow to turn the hook off, because a Bash call cannot change
the environment of the hook that judges it.

This is a guard against reading by accident or habit, not a sandbox. It reads paths and command
text, so a command that builds a path at run time (a script, a variable) gets through.

A Bash command is split into simple commands. Each one is judged from the directory that earlier
`cd` commands left it in, by where its path arguments resolve, not by what its text says. The text
of a git or gh message option is not a path. If shlex cannot parse the command, only a literal
benchmarks/dev or benchmarks/holdout in the text blocks it: blocking every unparsable command
would also block harmless heredoc and message bodies, and the shell would reject the rest.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from collections.abc import Iterator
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

TEXT_OPTIONS = {
    "git": ("-m", "--message"),
    "gh": ("-t", "--title", "-b", "--body", "-m", "--message", "-f", "--raw-field"),
}
GIT_MESSAGE_COMMANDS = frozenset(("commit", "tag", "merge", "notes", "stash", "revert"))
LAUNCHERS = frozenset(("env", "command", "sudo", "nohup", "time", "exec", "nice", "xargs", "uv"))
TEXT_SINKS = frozenset(("cat", "tee", "gh", "git", "echo", "printf"))
READERS = frozenset(
    {
        *("grep", "egrep", "fgrep", "rg", "ag", "ack", "find", "fd", "tree", "cat", "head", "tail"),
        *("less", "more", "bat", "cp", "mv", "rsync", "tar", "zip", "wc", "sed", "awk"),
        *("jq", "du", "strings", "open", "git"),
    }
)
WALKS_THE_TREE = frozenset(("find", "tree", "du", "ack", "cp", "mv", "rsync", "tar", "zip"))
SKIPS_IGNORED_FILES = frozenset(("rg", "ag", "fd"))
GREPS = frozenset(("grep", "egrep", "fgrep"))
SCANS_CWD_BY_DEFAULT = frozenset(
    ("rg", "ag", "fd", "find", "tree", "du", "ack", "grep", "egrep", "fgrep", "ls")
)

_PUNCTUATION = ";&|()<>\n"
_PATH_SEPARATORS = re.compile(r"""[\s'"`;|&<>(),=:]+""")
_ASSIGNMENT = re.compile(r"\w+=")
_HEREDOC = re.compile(
    r"""((?<!<)<<-?\s*(['"]?)(\w+)\2[^\n]*)\n(.*?)\n[ \t]*\3[ \t]*(?=\n|$)""", re.DOTALL
)
_SUBSTITUTION = re.compile(r"\$\((.*)\)|`(.*?)`", re.DOTALL)
_LITERAL = re.compile(r"(?<![\w.-])benchmarks/(?!scoring\b|__init__\.py)\S")
_UNRESTRICTED = re.compile(r"-u+|--unrestricted|--no-ignore\S*")
_GREP_RECURSIVE = re.compile(r"-[a-zA-Z]*[rR][a-zA-Z]*|--recursive|--dereference-recursive")
_LS_RECURSIVE = re.compile(r"-[a-zA-Z]*R[a-zA-Z]*|--recursive")

_RANK = ("above", "root", "inside")


def resolve(text: str, cwd: str) -> str:
    return os.path.normpath(Path.cwd() / cwd / Path(text).expanduser())


def classify(path: Path, root: Path) -> str | None:
    pairs = zip(path.parts, path.parts[1:])  # noqa: B905
    if any(a == "benchmarks" and b in PROTECTED for a, b in pairs):
        return "inside"
    if path == root:
        return "root"
    if path.is_relative_to(root):
        return "inside" if path.relative_to(root).parts[0] not in ALLOWED_UNDER_BENCHMARKS else None
    if root.is_relative_to(path):
        return "above"
    return None


def reach(text: str, cwd: str, project_dir: Path) -> str | None:
    """Return "inside" for a path in the answers, "root" for benchmarks itself, "above" for an
    ancestor of it, and None for anything else."""
    try:
        joined = resolve(text, cwd)
        kinds = [
            classify(Path(p), project_dir / "benchmarks")
            for p in {joined, os.path.realpath(joined)}
        ]
    except (ValueError, OSError):
        return None
    found = [kind for kind in kinds if kind is not None]
    return max(found, key=_RANK.index) if found else None


def simple_commands(command: str, cwd: str) -> Iterator[tuple[list[str], str]]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=_PUNCTUATION)
    lexer.whitespace_split = True
    lexer.whitespace = " \t\r"
    lexer.commenters = ""
    argv: list[str] = []
    scopes: list[str] = []
    previous = cwd
    for token in [*lexer, ";"]:
        if not set(token) <= set(_PUNCTUATION):
            argv.append(token)
            continue
        if "<" in token or ">" in token:
            continue
        if argv:
            yield argv, cwd
            cwd, previous = directory_after(argv, cwd, previous)
            argv = []
        for char in token:
            if char == "(":
                scopes.append(cwd)
            elif char == ")" and scopes:
                cwd = scopes.pop()


def split_argv(argv: list[str]) -> tuple[str, list[str]]:
    launched = False
    for index, arg in enumerate(argv):
        if _ASSIGNMENT.match(arg) or (launched and arg.startswith("-")):
            continue
        name = Path(arg).name
        if name in LAUNCHERS or (launched and name == "run"):
            launched = True
            continue
        return name, argv[index + 1 :]
    return "", []


def directory_after(argv: list[str], cwd: str, previous: str) -> tuple[str, str]:
    name, args = split_argv(argv)
    if name not in ("cd", "pushd"):
        return cwd, previous
    targets = [arg for arg in args if arg == "-" or not arg.startswith("-")]
    if not targets:
        return str(Path("~").expanduser()), cwd
    if targets[0] == "-":
        return previous, cwd
    if re.search(r"[$`]", targets[0]):
        return cwd, cwd
    return resolve(targets[0], cwd), cwd


def without_message_text(name: str, args: list[str]) -> Iterator[str]:
    options = TEXT_OPTIONS.get(name, ())
    if name == "git" and git_subcommand(name, args) not in GIT_MESSAGE_COMMANDS:
        options = ()
    skip_next = False
    for arg in args:
        if skip_next:
            skip_next = False
        elif arg in options:
            skip_next = True
        elif arg.partition("=")[0] in options or (len(arg) > 2 and arg[:2] in options):
            continue
        else:
            yield arg


def is_recursive(name: str, args: list[str]) -> bool:
    if name in WALKS_THE_TREE:
        return True
    if name in SKIPS_IGNORED_FILES:
        return any(_UNRESTRICTED.fullmatch(arg) for arg in args)
    if name in GREPS:
        return any(_GREP_RECURSIVE.fullmatch(arg) for arg in args)
    if name == "ls":
        return any(_LS_RECURSIVE.fullmatch(arg) for arg in args)
    return git_subcommand(name, args) == "grep"


def git_subcommand(name: str, args: list[str]) -> str:
    return next((arg for arg in args if not arg.startswith("-")), "") if name == "git" else ""


def looks_like_path(token: str, cwd: str) -> bool:
    return "/" in token or token in (".", "..") or Path(resolve(token, cwd)).exists()


def blocks_simple(argv: list[str], cwd: str, project_dir: Path) -> bool:
    name, args = split_argv(argv)
    operands = list(without_message_text(name, args))
    candidates = [
        token
        for arg in operands
        for token in (arg, *_PATH_SEPARATORS.split(arg))
        if token and not token.startswith("-") and looks_like_path(token, cwd)
    ]
    kinds = {reach(token, cwd, project_dir) for token in candidates}
    if "inside" in kinds or reach(".", cwd, project_dir) == "inside":
        return True
    recursive = is_recursive(name, args)
    if "root" in kinds and (name in READERS or recursive):
        return True
    if recursive:
        targets = [
            arg for arg in operands if arg in (".", "..") or Path(resolve(arg, cwd)).exists()
        ]
        scans_cwd = name in SCANS_CWD_BY_DEFAULT or git_subcommand(name, args) == "grep"
        if not targets and scans_cwd:
            targets = ["."]
        if any(reach(target, cwd, project_dir) in ("root", "above") for target in targets):
            return True
    return any(blocks_substitution(arg, cwd, project_dir) for arg in args)


def blocks_substitution(text: str, cwd: str, project_dir: Path) -> bool:
    return any(
        blocks_command(found.group(1) or found.group(2), cwd, project_dir)
        for found in _SUBSTITUTION.finditer(text)
    )


def blocks_command(command: str, cwd: str, project_dir: Path) -> bool:
    expanded: list[str] = []

    def drop_text(found: re.Match[str]) -> str:
        header = found.group(1)
        before = re.split(r"[;&|(\n]", found.string[: found.start()])[-1]
        if split_argv(before.split())[0] not in TEXT_SINKS or "|" in header:
            return found.group(0)
        if not found.group(2):
            expanded.append(found.group(4))
        return header

    command = _HEREDOC.sub(drop_text, command)
    if any(blocks_substitution(body, cwd, project_dir) for body in expanded):
        return True
    try:
        return any(
            blocks_simple(argv, where, project_dir) for argv, where in simple_commands(command, cwd)
        )
    except ValueError:
        return bool(_LITERAL.search(command))


def blocks_tool(tool: str, arguments: dict[str, Any], cwd: str, project_dir: Path) -> bool:
    if tool == "Bash":
        return blocks_command(str(arguments.get("command", "")), cwd, project_dir)
    path = arguments.get("path") or arguments.get("file_path")
    if tool == "Read":
        return bool(path) and reach(str(path), cwd, project_dir) == "inside"
    if tool in ("Grep", "Glob"):
        pattern = arguments.get("glob" if tool == "Grep" else "pattern")
        texts = [str(pattern)] if pattern else []
        if path and pattern:
            texts.append(str(Path(str(path)) / str(pattern)))
        if path and reach(str(path), cwd, project_dir) in ("inside", "root"):
            return True
        return any(reach(text, cwd, project_dir) == "inside" for text in texts)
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
