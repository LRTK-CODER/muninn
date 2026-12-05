"""PreToolUse hook: refuse the raw commands that the gates of `devgates` replace.

Claude Code sends the tool call as JSON on stdin. Exit code 2 blocks the call and shows stderr to
the agent. Any other exit code lets it through, so a hook that cannot read its input, or that
fails, lets the call through with exit code 1.

The gates (`devgates.round`, `devgates.post`, `devgates.merge`) check a rule and then make the call
themselves. This hook takes the raw command away, so a slip meets a refusal that names the command
to use. It reads words, not behaviour: a command built at run time (a variable, a script that
builds it, a program that is not named as one) gets through. No environment variable turns it off.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import NamedTuple

from block_benchmark_data import _HEREDOC, simple_commands

BLOCKED_EXIT_CODE = 2


class Refusal(NamedTuple):
    text: str


Applies = Callable[[Sequence[str], str, Sequence[str]], bool]


class RawCommand(NamedTuple):
    program: str
    words: tuple[str, ...]
    when: Callable[[list[str]], bool] | None
    refusal: Refusal


_ASSIGNMENT = re.compile(r"\w+=")
_PYTHON = re.compile(r"python[\d.]*")
_KEYWORDS = frozenset(("do", "then", "else", "elif", "if", "while", "until", "{", "!"))

_SUDO_VALUES = frozenset(("-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U", "-r", "-t"))
_XARGS_VALUES = frozenset(("-I", "-J", "-n", "-P", "-L", "-s", "-d", "-a", "-E", "-R", "-S"))
_PREFIX_VALUES: dict[str, frozenset[str]] = {
    "env": frozenset(("-u", "-C", "-S", "-P", "--unset", "--chdir")),
    "nohup": frozenset(),
    "command": frozenset(),
    "builtin": frozenset(),
    "exec": frozenset(("-a",)),
    "time": frozenset(),
    "nice": frozenset(("-n", "--adjustment")),
    "sudo": _SUDO_VALUES,
    "xargs": _XARGS_VALUES,
}
_TIMEOUTS = frozenset(("timeout", "gtimeout"))
_TIMEOUT_VALUES = frozenset(("-s", "-k", "--signal", "--kill-after"))
_LOOKUP_FLAGS = frozenset(("-v", "-V"))
_UV_VALUES = frozenset(
    (
        *("--allow-insecure-host", "--cache-dir", "--color", "--config-file", "--config-setting"),
        *("--config-settings-package", "--default-index", "--directory", "--env-file"),
        *("--exclude-newer", "--exclude-newer-package", "--extra", "--extra-index-url"),
        *("--find-links", "--fork-strategy", "--group", "--index", "--index-strategy"),
        *("--index-url", "--keyring-provider", "--link-mode", "--no-binary-package"),
        *("--no-build-isolation-package", "--no-build-package", "--no-editable-package"),
        *("--no-extra", "--no-group", "--no-sources-package", "--only-group", "--package"),
        *("--prerelease", "--prerelease-package", "--project", "--python", "--python-platform"),
        *("--refresh-package", "--reinstall-package", "--resolution", "--upgrade-group"),
        *("--upgrade-package", "--with", "--with-editable", "--with-requirements"),
        *("-C", "-P", "-f", "-i", "-p", "-w"),
    )
)
_GH_VALUES = frozenset(("-R", "--repo"))
_GIT_VALUES = frozenset(
    (
        *("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--exec-path"),
        "--config-env",
    )
)
_PYTHON_VALUES = "cmWX"
_API_VALUES = frozenset(("--header", "--jq", "--template", "--hostname", "--cache", "--preview"))
_API_FIELDS = frozenset(("--field", "--raw-field", "--input"))
_API_SHORT_VALUES = "XfFHqtp"


def basename(word: str) -> str:
    return word.rsplit("/", 1)[-1]


def skip_options(words: Sequence[str], with_value: frozenset[str]) -> list[str]:
    index = 0
    while index < len(words):
        word = words[index]
        if word == "--":
            index += 1
            break
        if _ASSIGNMENT.match(word):
            index += 1
        elif word.startswith("-") and len(word) > 1:
            index += 2 if word in with_value else 1
        else:
            break
    return list(words[index:])


def moved_to(words: Sequence[str], index: int, cwd: str) -> str:
    """The folder after the option at `index`, which is `--directory` when it moves it."""
    word = words[index]
    if word == "--directory" and index + 1 < len(words):
        return os.path.normpath(Path(cwd) / Path(words[index + 1]).expanduser())
    if word.startswith("--directory="):
        return os.path.normpath(Path(cwd) / Path(word.partition("=")[2]).expanduser())
    return cwd


def uv_command(words: Sequence[str], cwd: str) -> tuple[list[str], str] | None:
    """What `uv ...` runs and the folder it runs in, or None when it is not `uv run`."""
    index = 0
    while index < len(words) and words[index].startswith("-"):
        cwd = moved_to(words, index, cwd)
        index += 2 if words[index] in _UV_VALUES else 1
    if index >= len(words) or words[index] != "run":
        return None
    rest = list(words[index + 1 :])
    index = 0
    while index < len(rest):
        word = rest[index]
        if word == "--":
            return rest[index + 1 :], cwd
        if word in ("-m", "--module"):
            return ["python", "-m", *rest[index + 1 :]], cwd
        if not word.startswith("-"):
            break
        cwd = moved_to(rest, index, cwd)
        index += 2 if word in _UV_VALUES else 1
    return rest[index:], cwd


def python_module(words: Sequence[str]) -> list[str]:
    """`python -m muninn.cli.app run start` is the program `muninn`, and `python -m devgates.post`
    is the program `devgates.post`. The module may be attached (`-mdevgates.post`) or follow other
    short flags (`-Im devgates.post`), and an option with a value (`-W error`) may come first."""
    if not words or not _PYTHON.fullmatch(basename(words[0])):
        return list(words)
    index = 1
    while index < len(words):
        word = words[index]
        if word == "-" or not word.startswith("-") or word.startswith("--"):
            break
        letters, attached = short_letters(word, _PYTHON_VALUES)
        if letters[-1] not in _PYTHON_VALUES:
            index += 1
        elif letters[-1] == "c":
            break
        elif letters[-1] == "m":
            module = attached or (words[index + 1] if index + 1 < len(words) else "")
            skipped = 1 if attached else 2
            if module.split(".")[0] == "muninn":
                return ["muninn", *words[index + skipped :]]
            if module.split(".")[0] == "devgates":
                return [module, *words[index + skipped :]]
            return list(words)
        else:
            index += 1 if attached else 2
    return list(words)


def strip_prefix(argv: Sequence[str], cwd: str) -> tuple[list[str], str]:
    """The real program of a simple command and its words, with what stands in front removed,
    and the folder it runs in."""
    words = list(argv)
    while words:
        head = words[0]
        name = basename(head)
        if _ASSIGNMENT.match(head) or head in _KEYWORDS:
            words = words[1:]
        elif name in _PREFIX_VALUES:
            if name == "command" and any(word in _LOOKUP_FLAGS for word in words[1:2]):
                return [], cwd
            words = skip_options(words[1:], _PREFIX_VALUES[name])
        elif name in _TIMEOUTS:
            words = skip_options(words[1:], _TIMEOUT_VALUES)[1:]
        elif name == "uv":
            inner = uv_command(words[1:], cwd)
            if inner is None:
                return words, cwd
            words, cwd = inner
        else:
            return python_module(words), cwd
    return [], cwd


def positionals_after(
    args: Sequence[str], words: Sequence[str], with_value: frozenset[str]
) -> list[str] | None:
    """The options and operands left after the leading words `words`, or None if they differ."""
    need = list(words)
    rest: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if not need:
            rest.extend(args[index:])
            break
        if arg.startswith("-") and len(arg) > 1:
            rest.append(arg)
            if arg in with_value and index + 1 < len(args):
                rest.append(args[index + 1])
                index += 1
        elif arg == need[0]:
            need.pop(0)
        else:
            return None
        index += 1
    return None if need else rest


def short_letters(arg: str, value_letters: str) -> tuple[str, str]:
    """The letters of a cluster of short flags, up to the first one that takes a value, and the
    text that follows that letter in the word."""
    for index, letter in enumerate(arg[1:], start=1):
        if letter in value_letters:
            return arg[1 : index + 1], arg[index + 1 :]
    return arg[1:], ""


def has_option(
    args: Sequence[str], long_names: Sequence[str], short_names: str, value_letters: str
) -> bool:
    for arg in args:
        if arg == "--":
            return False
        if arg.startswith("--"):
            if arg.partition("=")[0] in long_names:
                return True
        elif arg.startswith("-") and len(arg) > 1:
            letters, _ = short_letters(arg, value_letters)
            if any(letter in letters for letter in short_names):
                return True
    return False


def carries_text(args: list[str]) -> bool:
    return has_option(args, ("--body", "--body-file", "--title"), "bFt", "abFlmptBrR")


def carries_comment(args: list[str]) -> bool:
    return has_option(args, ("--comment",), "c", "crR")


def is_milestone_endpoint(path: str) -> bool:
    """`repos/<owner>/<repo>/milestones` or `repos/<owner>/<repo>/milestones/<number>`."""
    segments = path.partition("?")[0].strip("/").split("/")
    if len(segments) not in (4, 5) or segments[0] != "repos" or segments[3] != "milestones":
        return False
    return all(segments[1:3]) and (len(segments) == 4 or segments[4].isdecimal())


def api_option(args: Sequence[str], index: int) -> tuple[str, str, int]:
    """What the word at `index` of a `gh api` command is: its kind, its value and its width."""
    arg = args[index]
    following = args[index + 1] if index + 1 < len(args) else ""
    if not arg.startswith("-"):
        return "path", arg, 1
    if arg == "--method":
        return "method", following, 2
    if arg.startswith("--method="):
        return "method", arg.partition("=")[2], 1
    if arg in _API_FIELDS:
        return "field", following, 2
    if arg in _API_VALUES:
        return "other", following, 2
    if arg.startswith(("--field=", "--raw-field=", "--input=")):
        return "field", arg.partition("=")[2], 1
    if arg.startswith("--") or len(arg) == 1:
        return "other", "", 1
    letters, attached = short_letters(arg, _API_SHORT_VALUES)
    last = letters[-1]
    if last not in _API_SHORT_VALUES:
        return "other", "", 1
    kind = "method" if last == "X" else "field" if last in "fF" else "other"
    return (kind, attached, 1) if attached else (kind, following, 2)


def matches_full_command_line(args: list[str]) -> bool:
    return has_option(args, ("--full",), "f", "FGMNPTUdgstu")


def writes_through_api(args: list[str]) -> bool:
    path = ""
    method = ""
    field = False
    index = 0
    while index < len(args):
        kind, value, step = api_option(args, index)
        if kind == "path" and not path:
            path = value
        elif kind == "method":
            method = value
        elif kind == "field":
            field = True
        index += step
    written = field or method.upper() not in ("", "GET")
    return written and not is_milestone_endpoint(path)


def _refusal(program: str, shown: str, why: str, instead: str) -> Refusal:
    return Refusal(f"Blocked: `{f'{program} {shown}'.strip()}` {why}. {instead}")


_ROUND = (
    "Use `uv run python -m devgates.round freeze <rule.md>` and then "
    "`uv run python -m devgates.round start <name> --checkout <folder>`: a real run is a slot "
    "of a frozen round (decision 0067)."
)
_POST = (
    "Write the text to a file and use `uv run python -m devgates.post --source <evidence file> "
    "-- <the gh command> --body-file <message file>`: give the text with `--body-file <message "
    "file>`, not inline, and name the files its numbers come from with `--source <evidence "
    "file>`. It checks the numbers of the text against those files and then posts "
    "(decision 0067)."
)
_CLOSE = (
    "Write the comment to a file and post it first with `uv run python -m devgates.post "
    "--source <evidence file> -- issue comment <n> --body-file <message file>` (name the files "
    "its numbers come from with `--source <evidence file>`), then close with no comment "
    "(decision 0067)."
)
_MERGE = (
    "Use `uv run python -m devgates.merge <PR>`: it checks the review and the checks before it "
    "merges (decision 0067)."
)
_API = (
    "There is no write through `gh api`. A post goes through `uv run python -m devgates.post "
    "--source <evidence file> -- <gh issue or gh pr command> --body-file <message file>` (write "
    "the text to a file, and name the files its numbers come from with `--source <evidence "
    "file>`), and a merge through `uv run python -m devgates.merge <PR>` (decision 0067). "
    "Milestones are let through."
)
_WAIT = (
    "Such a wait matches its own shell, whose command line holds the text it looks for, and never "
    "ends; wait for a file the job writes when it ends, with a deadline "
    "(`for i in $(seq 240); do [ -f <file> ] && break; sleep 30; done; [ -f <file> ]`)."
)
_CAP = "There is no command to use instead: the spending cap is the owner's to set."


def _entries(
    program: str,
    commands: Sequence[tuple[str, ...]],
    why: str,
    instead: str,
    when: Callable[[list[str]], bool] | None = None,
) -> list[RawCommand]:
    return [
        RawCommand(program, words, when, _refusal(program, " ".join(words), why, instead))
        for words in commands
    ]


TABLE: tuple[RawCommand, ...] = (
    *_entries(
        "muninn",
        [("run", "start"), ("run", "resume"), ("run", "rerun")],
        "starts a real run outside a round",
        _ROUND,
    ),
    *_entries("muninn", [("node", "chat")], "spends on a real model outside a round", _ROUND),
    *_entries(
        "muninn",
        [("bench", "scan"), ("bench", "rerun")],
        "starts real runs outside a round",
        _ROUND,
    ),
    *_entries("muninn", [("spend", "cap"), ("spend", "uncap")], "changes the cap", _CAP),
    *_entries(
        "gh",
        [("issue", "create"), ("issue", "comment")],
        "posts to GitHub without the check",
        _POST,
    ),
    *_entries(
        "gh",
        [("pr", "create"), ("pr", "comment"), ("pr", "review")],
        "posts to GitHub without the check",
        _POST,
    ),
    *_entries(
        "gh",
        [("issue", "edit"), ("pr", "edit")],
        "carries a text and posts it without the check",
        _POST,
        carries_text,
    ),
    *_entries(
        "gh",
        [("issue", "close"), ("pr", "close"), ("issue", "reopen"), ("pr", "reopen")],
        "carries a comment and posts it without the check",
        _CLOSE,
        carries_comment,
    ),
    *_entries(
        "pgrep",
        [()],
        "matches the full command line",
        _WAIT,
        matches_full_command_line,
    ),
    *_entries(
        "pkill",
        [()],
        "matches the full command line",
        _WAIT,
        matches_full_command_line,
    ),
    *_entries("gh", [("pr", "merge")], "merges without the check", _MERGE),
    *_entries("gh", [("api",)], "writes to GitHub without the check", _API, writes_through_api),
)


_OPEN = (
    'Run `uv run python -m devgates.pstack open <playbook> --task "<the goal>"` first. '
    "`<playbook>` is the file name of a playbook of pstack's poteto-mode (feature, bug-fix, "
    "investigation, refactoring, ...), and the skill `start-pstack` says how to pick it. The "
    "command keeps the playbook's steps for this session. Reading, answering, notes under "
    ".audit/ and handoffs under docs/handoff/ need no record (decision 0079)."
)

SESSION_TABLE: tuple[RawCommand, ...] = (
    *_entries("git", [("commit",), ("push",)], "runs before this session opened pstack", _OPEN),
    *_entries("devgates.post", [()], "posts to GitHub before this session opened pstack", _OPEN),
    *_entries("devgates.merge", [()], "merges before this session opened pstack", _OPEN),
    *_entries(
        "devgates.round",
        [("freeze",), ("start",), ("post",)],
        "changes a round before this session opened pstack",
        _OPEN,
    ),
)


class Scope(NamedTuple):
    """The commands to refuse, and a test of whether one of them applies where it is run."""

    table: tuple[RawCommand, ...]
    applies: Applies | None = None


TABLE_SCOPE = Scope(TABLE)


def refusal(argv: Sequence[str]) -> Refusal | None:
    """The refusal for one simple command, or None when it may run."""
    return table_refusal(strip_prefix(argv, ".")[0])


def table_refusal(words: Sequence[str], table: tuple[RawCommand, ...] = TABLE) -> Refusal | None:
    if not words:
        return None
    program = basename(words[0])
    values = {"gh": _GH_VALUES, "git": _GIT_VALUES}.get(program, frozenset())
    for raw in table:
        if raw.program != program:
            continue
        rest = positionals_after(words[1:], raw.words, values)
        if rest is not None and (raw.when is None or raw.when(rest)):
            return raw.refusal
    return None


_SEPARATORS = re.compile(r"\n|;|&&|\|\||\||&")
_SHELLS = frozenset(("sh", "bash", "zsh", "dash", "ksh"))
_SHELL_VALUES = frozenset(("-o", "+o", "-O", "+O", "--rcfile", "--init-file"))
_SHELL_SHEBANG = re.compile(r"#!.*\b(sh|bash|zsh|dash|ksh)\b")
_MAX_SCRIPT_BYTES = 200_000
_MAX_DEPTH = 5


def boundary_commands(text: str) -> Iterator[list[str]]:
    for part in _SEPARATORS.split(text):
        yield [word.strip("'\"") for word in part.split()]


def shell_string_or_file(words: Sequence[str]) -> tuple[str | None, str | None]:
    """The text a shell command runs from its arguments, and the file it runs: one or neither."""
    name = basename(words[0])
    if name == "eval":
        return (" ".join(words[1:]) or None), None
    if name in ("source", "."):
        return None, (words[1] if len(words) > 1 else None)
    if name not in _SHELLS:
        return None, None
    index = 1
    command = False
    while index < len(words):
        word = words[index]
        if word == "--":
            index += 1
            break
        if word in _SHELL_VALUES:
            index += 2
            continue
        if len(word) < 2 or word[0] not in "-+":
            break
        command = command or (word[0] == "-" and not word.startswith("--") and "c" in word)
        index += 1
    following = words[index] if index < len(words) else None
    return (following, None) if command else (None, following)


def program_file(words: Sequence[str]) -> str | None:
    """The first word as a path to a script: a program is never named this way except gh/muninn."""
    head = words[0]
    if "/" not in head or basename(head) in ("gh", "muninn"):
        return None
    return head


def read_script(path: str, cwd: str) -> str | None:
    try:
        target = Path(cwd) / Path(path).expanduser()
        if not target.is_file() or target.stat().st_size >= _MAX_SCRIPT_BYTES:
            return None
        return target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, ValueError, RuntimeError):
        return None


def runs_a_shell(text: str) -> bool:
    return any(basename(word) in _SHELLS for word in text.split())


_WORD_START = " \t\n;&|("


def line_end(text: str, start: int) -> int:
    found = text.find("\n", start)
    return len(text) if found < 0 else found


def backtick_end(text: str, start: int) -> int:
    """The index after the backtick that closes the one at `start`, or the end of the text."""
    index = start + 1
    while index < len(text):
        if text[index] == "\\":
            index += 2
        elif text[index] == "`":
            return index + 1
        else:
            index += 1
    return len(text)


def ansi_quote_end(text: str, start: int) -> int:
    """The index after the `$'...'` that begins at `start`."""
    index = start + 2
    while index < len(text):
        if text[index] == "\\":
            index += 2
        elif text[index] == "'":
            return index + 1
        else:
            index += 1
    return len(text)


def backslash_pair(text: str, start: int) -> tuple[str, int]:
    """A backslash and the character it escapes. A backslash before a newline joins the lines."""
    pair = text[start : start + 2]
    return ("" if pair == "\\\n" else pair), start + 2


def substitution(text: str, start: int, found: list[str]) -> tuple[str, int] | None:
    """The `$(...)` or backtick substitution at `start` with its comments cut, and its end. The
    text it runs is added to `found`."""
    if text.startswith("$(", start):
        inner, end = scan_shell(text, start + 2, ")", [])
        found.append(text[start + 2 : end - (text[end - 1] == ")")])
        return f"$({inner})", end
    if text[start] == "`":
        end = backtick_end(text, start)
        closed = end - 1 > start and text[end - 1] == "`"
        found.append(text[start + 1 : end - closed].replace("\\`", "`"))
        return text[start:end], end
    return None


def double_quote(text: str, start: int, found: list[str]) -> tuple[str, int]:
    """The double-quoted word at `start` and the index after it. Its substitutions are added to
    `found` and left out of the word, because the quotes inside them are not the quotes of the
    word that shlex reads."""
    out = ['"']
    index = start + 1
    while index < len(text):
        char = text[index]
        piece = backslash_pair(text, index) if char == "\\" else None
        if not piece and (inner := substitution(text, index, found)):
            piece = ("$()", inner[1])
        if piece:
            out.append(piece[0])
            index = piece[1]
            continue
        out.append(char)
        index += 1
        if char == '"':
            return "".join(out), index
    return "".join(out), len(text)


def quoted(text: str, start: int, found: list[str]) -> tuple[str, int] | None:
    """The backslash pair, quoted word or substitution at `start`, and the index after it."""
    char = text[start]
    if char == "\\":
        return backslash_pair(text, start)
    if char == "'":
        end = text.find("'", start + 1) + 1 or len(text)
        return text[start:end], end
    if char == '"':
        return double_quote(text, start, found)
    if text.startswith("$'", start):
        end = ansi_quote_end(text, start)
        return text[start:end], end
    return substitution(text, start, found)


def scan_shell(text: str, start: int, close: str, found: list[str]) -> tuple[str, int]:
    """The shell text from `start` with its comments cut out, and the index after `close`.

    A `#` at the start of a word, outside quotes, begins a comment that runs to the end of the
    line. Single quotes, double quotes, `$'...'`, `$(...)`, backticks and a backslash are walked
    over, so a `#` or a quote inside them does not count. The text of each substitution outside
    single quotes is added to `found`.
    """
    out: list[str] = []
    index = start
    depth = 0
    while index < len(text):
        char = text[index]
        piece = quoted(text, index, found)
        if piece:
            out.append(piece[0])
            index = piece[1]
        elif char == "#" and (index == start or text[index - 1] in _WORD_START):
            index = line_end(text, index)
        elif close and char == ")" and depth == 0:
            return "".join(out), index + 1
        else:
            depth += (char == "(") - (char == ")") if close else 0
            out.append(char)
            index += 1
    return "".join(out), len(text)


def split_heredocs(text: str) -> tuple[str, list[str]]:
    """The text without heredoc bodies, and the bodies that a shell reads as commands."""
    bodies: list[str] = []

    def drop(found: re.Match[str]) -> str:
        before = re.split(r"[;&|(\n]", found.string[: found.start()])[-1]
        if runs_a_shell(before + " " + found.group(1)):
            bodies.append(found.group(4))
        return found.group(1)

    return _HEREDOC.sub(drop, text), bodies


def judge_script(text: str, cwd: str, depth: int, scope: Scope) -> Refusal | None:
    return judge_text(text, cwd, follow_files=False, depth=depth, scope=scope)


def is_shell_text(text: str) -> bool:
    first = text.split("\n", 1)[0]
    return not first.startswith("#!") or bool(_SHELL_SHEBANG.match(first))


def judge_words(  # noqa: PLR0913
    words: list[str],
    cwd: str,
    *,
    follow_files: bool,
    depth: int,
    scope: Scope,
    prefix: Sequence[str] = (),
) -> Refusal | None:
    if not words:
        return None
    found = table_refusal(words, scope.table)
    if found and (scope.applies is None or scope.applies(words, cwd, prefix)):
        return found
    string, path = shell_string_or_file(words)
    if string:
        return judge_text(string, cwd, follow_files=follow_files, depth=depth + 1, scope=scope)
    if not follow_files:
        return None
    named_as_a_program = path is None
    if named_as_a_program:
        path = program_file(words)
    text = read_script(path, cwd) if path else None
    if text is None or (named_as_a_program and not is_shell_text(text)):
        return None
    return judge_script(text, cwd, depth + 1, scope)


def judge_text(
    text: str,
    cwd: str,
    *,
    follow_files: bool = True,
    depth: int = 0,
    scope: Scope = TABLE_SCOPE,
) -> Refusal | None:
    if depth > _MAX_DEPTH:
        return None
    text, bodies = split_heredocs(text)
    for body in bodies:
        found = judge_text(body, cwd, follow_files=follow_files, depth=depth + 1, scope=scope)
        if found:
            return found
    substitutions: list[str] = []
    text, _ = scan_shell(text, 0, "", substitutions)
    for inner in substitutions:
        found = judge_text(inner, cwd, follow_files=follow_files, depth=depth + 1, scope=scope)
        if found:
            return found
    try:
        commands = list(simple_commands(text, cwd))
    except ValueError:
        commands = [(argv, cwd) for argv in boundary_commands(text)]
    for argv, where in commands:
        words, directory = strip_prefix(argv, where)
        found = judge_words(
            words,
            directory,
            follow_files=follow_files,
            depth=depth,
            scope=scope,
            prefix=argv[: max(0, len(argv) - len(words))],
        )
        if found:
            return found
    return None


_RECORDS = Refusal(
    "Blocked: `.audit/gates/` holds the records of the gates, and only `devgates` writes them "
    "(decision 0067). There is no tool to use instead: run the `devgates` command that makes the "
    "record."
)


def is_a_record(file_path: str, cwd: str) -> bool:
    """Whether the path lies under a `.audit/gates` folder, in the main checkout or a worktree."""
    joined = os.path.normpath(Path(cwd) / Path(file_path).expanduser())
    for candidate in {joined, os.path.realpath(joined)}:
        parts = Path(candidate).parts
        # The system python3 that runs this hook may be 3.9, which has no itertools.pairwise.
        if any(a == ".audit" and b == "gates" for a, b in zip(parts, parts[1:])):  # noqa: B905, RUF007
            return True
    return False


_EDIT = Refusal(
    "Blocked: this session has not opened pstack, so it may not edit the repository. " + _OPEN
)
_EDIT_TOOLS = ("Write", "Edit", "NotebookEdit")
_UNGATED_FOLDERS = ((".audit",), ("docs", "handoff"))


def main_checkout_of(folder: Path) -> tuple[Path, Path] | None:
    """The main checkout of the repository that holds `folder` and the working folder of `folder`,
    found as `devgates/paths.py` finds it, without importing it: the system python3 may be older."""
    arguments = ["rev-parse", "--path-format=absolute", "--git-common-dir", "--show-toplevel"]
    try:
        done = subprocess.run(  # noqa: S603
            ["git", "-C", str(folder), *arguments],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    lines = done.stdout.splitlines()
    if done.returncode != 0 or len(lines) != 2 or Path(lines[0]).name != ".git":
        return None
    return Path(lines[0]).parent, Path(lines[1])


def has_record(session: str, main: Path) -> bool:
    return (main / ".audit" / "gates" / "pstack" / f"{session}.json").is_file()


def assigned(prefix: Sequence[str], name: str) -> str | None:
    """The value of the last `NAME=value` among the words that stood in front of a command."""
    value = None
    for word in prefix:
        key, equals, rest = word.partition("=")
        if equals and key == name:
            value = rest
    return value


def git_folder(words: Sequence[str], cwd: str, prefix: Sequence[str] = ()) -> str | None:
    """The folder that a `git` command works on, placed as git does: the work tree first, else the
    git dir (its parent when it is a `.git`), else the folder after its `-C` options. A work tree or
    a git dir comes from an option or from `GIT_WORK_TREE` and `GIT_DIR` in front of the command,
    and a relative one is read against the folder after the `-C` options. None for another
    program."""
    if basename(words[0]) != "git":
        return None
    folder = cwd
    work_tree = git_dir = None
    index = 1
    while index < len(words) and words[index].startswith("-"):
        word = words[index]
        name, equals, value = word.partition("=")
        if word == "-C" and index + 1 < len(words):
            folder = os.path.normpath(Path(folder) / Path(words[index + 1]).expanduser())
        elif word in ("--work-tree", "--git-dir") and index + 1 < len(words):
            work_tree, git_dir = (
                (words[index + 1], git_dir)
                if word == "--work-tree"
                else (work_tree, words[index + 1])
            )
        elif equals and name == "--work-tree":
            work_tree = value
        elif equals and name == "--git-dir":
            git_dir = value
        index += 2 if word in _GIT_VALUES else 1
    work_tree = work_tree or assigned(prefix, "GIT_WORK_TREE")
    git_dir = git_dir or assigned(prefix, "GIT_DIR")

    def placed(path: str) -> str:
        return os.path.normpath(Path(folder) / Path(path).expanduser())

    if work_tree:
        return placed(work_tree)
    if git_dir:
        found = placed(git_dir)
        return str(Path(found).parent) if Path(found).name == ".git" else found
    return folder


def unopened(session: str, project: str) -> Applies:
    """Whether a command of the session is for the project and the session has no record there. The
    folder of a `git` command is placed as `git_folder` says, in its own repository, and a command
    whose folder is not in a repository, or that is not `git`, is for the project. A repository
    other than the project's is not the project's process. A project that cannot be placed lets
    everything through."""

    def applies(words: Sequence[str], cwd: str, prefix: Sequence[str]) -> bool:
        here = main_checkout_of(Path(project))
        if here is None or has_record(session, here[0]):
            return False
        folder = git_folder(words, cwd, prefix)
        there = main_checkout_of(Path(folder)) if folder and Path(folder).is_dir() else None
        return there is None or there[0] == here[0]

    return applies


def is_gated_edit(file_path: str, cwd: str, session: str, project: str) -> bool:
    """Whether the file is inside the repository of the project folder, in its main checkout or in
    one of its worktrees, outside `.audit/` and `docs/handoff/`, and the session has no record. A
    relative path is read against `cwd`, which need not be in the repository."""
    here = main_checkout_of(Path(project))
    if here is None or has_record(session, here[0]):
        return False
    real = Path(os.path.realpath(Path(cwd) / Path(file_path).expanduser()))
    folder = real.parent
    while not folder.is_dir() and folder != folder.parent:
        folder = folder.parent
    there = main_checkout_of(folder)
    if there is None or there[0] != here[0]:
        return False
    try:
        parts = real.relative_to(there[1]).parts
    except ValueError:
        return False
    return not any(parts[: len(kept)] == kept for kept in _UNGATED_FOLDERS)


def decide(
    tool: str,
    arguments: dict[str, object],
    cwd: str,
    session: str | None = None,
    project: str | None = None,
) -> Refusal | None:
    """`project` is the folder that the session works for (`CLAUDE_PROJECT_DIR`), `cwd` when it is
    not given."""
    if tool == "Bash":
        command = str(arguments.get("command", ""))
        found = judge_text(command, cwd)
        if found or session is None:
            return found
        return judge_text(
            command, cwd, scope=Scope(SESSION_TABLE, unopened(session, project or cwd))
        )
    file_path = arguments.get("notebook_path" if tool == "NotebookEdit" else "file_path")
    if not file_path:
        return None
    if tool in ("Write", "Edit") and is_a_record(str(file_path), cwd):
        return _RECORDS
    if (
        session
        and tool in _EDIT_TOOLS
        and is_gated_edit(str(file_path), cwd, session, project or cwd)
    ):
        return _EDIT
    return None


def main() -> int:
    try:
        call = json.load(sys.stdin)
        tool = str(call["tool_name"])
        arguments = call.get("tool_input") or {}
        cwd = str(call.get("cwd") or Path.cwd())
        session = call.get("session_id")
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as error:
        sys.stderr.write(f"gate_raw_commands: unreadable hook input: {error}\n")
        return 1
    try:
        found = decide(
            tool,
            arguments,
            cwd,
            session if isinstance(session, str) and session else None,
            os.environ.get("CLAUDE_PROJECT_DIR") or None,
        )
    except Exception as error:  # noqa: BLE001
        sys.stderr.write(f"gate_raw_commands: failed, so the call goes through: {error!r}\n")
        return 1
    if found:
        sys.stderr.write(found.text + "\n")
        return BLOCKED_EXIT_CODE
    return 0


if __name__ == "__main__":
    sys.exit(main())
