"""The record of the pstack playbook that a session works through (decision 0079).

`open` keeps the numbered steps of a playbook in
`<main checkout>/.audit/gates/pstack/<session>.json`, the folder the hook
`.claude/hooks/gate_raw_commands.py` reads. The hook refuses commits, pushes and edits of a session
that has no such file, and `devgates.merge` refuses while a step has no mark. A step is marked
`done`, `skipped`, or `later` when it happens at or after the merge.
"""

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from devgates.merge_records import RecordError
from devgates.paths import LayoutError, main_checkout

SESSION_VARIABLE = "CLAUDE_CODE_SESSION_ID"
PLUGINS_VARIABLE = "DEVGATES_PSTACK_PLUGINS"
PLUGIN_KEY = "pstack@cursor-plugins"
DEFAULT_PLUGINS = "~/.claude/plugins/installed_plugins.json"
REFUSED = 2
SHORT = 70
SESSION_NAME = re.compile(r"[\w-]+")
STEP_LINE = re.compile(r"(\d+)\. ")

Mark = Literal["done", "skipped", "later"]


class PstackError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Step:
    n: int
    text: str
    mark: Mark | None = None
    note: str | None = None


@dataclass(frozen=True, slots=True)
class Record:
    session: str
    playbook: str
    task: str
    opened_at: str
    steps: tuple[Step, ...]
    history: tuple[dict[str, Any], ...] = ()


def unfinished(record: Record) -> list[int]:
    """The steps that are not done: those with no mark, and those marked `later`."""
    return [step.n for step in record.steps if step.mark in (None, "later")]


def unmarked(record: Record) -> list[int]:
    """The steps that a merge waits for. A step marked `later` happens at or after the merge."""
    return [step.n for step in record.steps if step.mark is None]


def first_line(step: Step) -> str:
    line = step.text.splitlines()[0]
    return line if len(line) <= SHORT else line[: SHORT - 3] + "..."


def records_folder() -> Path:
    """The one folder of the records. The hook reads it too, so `DEVGATES_HOME` does not move it."""
    return main_checkout() / ".audit" / "gates" / "pstack"


def record_path(session: str) -> Path:
    return records_folder() / f"{session}.json"


def load_record(session: str) -> Record | None:
    """The record of the session, or None when it has not opened pstack."""
    path = record_path(session)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return Record(
            session=raw["session"],
            playbook=raw["playbook"],
            task=raw["task"],
            opened_at=raw["opened_at"],
            steps=tuple(Step(**step) for step in raw["steps"]),
            history=tuple(raw["history"]),
        )
    except (ValueError, KeyError, TypeError) as error:
        raise RecordError(f"{path} is not a record of a pstack session: {error!r}") from error


@contextmanager
def locked(session: str) -> Iterator[None]:
    """Hold the lock of the session's record, so that two calls cannot each read the record and
    write it back without the mark of the other."""
    path = record_path(session)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(path.name + ".lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def save_record(record: Record) -> None:
    path = record_path(record.session)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(asdict(record), indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def current_session() -> str:
    session = os.environ.get(SESSION_VARIABLE, "").strip()
    if not session:
        raise PstackError(
            f"{SESSION_VARIABLE} is not set, so there is no session to keep a record for. Run "
            "this from the Bash tool of a Claude Code session."
        )
    if not SESSION_NAME.fullmatch(session):
        raise PstackError(f"{SESSION_VARIABLE} is {session!r}, which is not a session name.")
    return session


def require_record(session: str) -> Record:
    record = load_record(session)
    if record is None:
        raise PstackError(
            f"session {session} has not opened pstack. Run `uv run python -m devgates.pstack "
            'open <playbook> --task "<the goal>"` first.'
        )
    return record


def project_root() -> Path:
    try:
        return main_checkout().resolve()
    except (LayoutError, subprocess.CalledProcessError, OSError) as error:
        raise PstackError(f"the main checkout of this repository was not found: {error}") from error


def find_install(project: Path) -> Path:
    """The install of the entry whose project is `project`, or else of a user-scoped entry."""
    plugins = Path(os.environ.get(PLUGINS_VARIABLE) or DEFAULT_PLUGINS).expanduser()
    try:
        entries = json.loads(plugins.read_text(encoding="utf-8"))["plugins"][PLUGIN_KEY]
        mine = [
            entry
            for entry in entries
            if entry.get("projectPath") and Path(entry["projectPath"]).resolve() == project
        ]
        users = [entry for entry in entries if entry.get("scope") == "user"]
        if mine or users:
            return Path([*mine, *users][0]["installPath"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise PstackError(f"could not read {PLUGIN_KEY} from {plugins}: {error!r}") from error
    raise PstackError(
        f"{plugins} has no {PLUGIN_KEY} entry whose projectPath is {project}, and none of "
        "user scope"
    )


def parse_steps(text: str) -> list[Step]:
    """A step is a line that starts with a number and a period, and the lines after it that are
    indented or follow it directly, up to the next step or up to a blank line that is followed by
    a line that is not indented."""
    blocks: list[tuple[int, list[str]]] = []
    current: list[str] | None = None
    blanks: list[str] = []
    for line in text.splitlines():
        found = STEP_LINE.match(line)
        if found:
            current = [line]
            blocks.append((int(found.group(1)), current))
            blanks = []
        elif current is None:
            continue
        elif not line.strip():
            blanks.append("")
        elif blanks and not line[0].isspace():
            current = None
        else:
            current.extend([*blanks, line])
            blanks = []
    return [Step(n, "\n".join(lines)) for n, lines in blocks]


def read_steps(playbook: str) -> tuple[str, list[Step]]:
    directory = find_install(project_root()) / "skills" / "poteto-mode" / "playbooks"
    known = sorted(path.stem for path in directory.glob("*.md"))
    name = playbook.removesuffix(".md")
    if name not in known:
        raise PstackError(
            f"there is no playbook {playbook!r}. The playbooks are {', '.join(known)}."
        )
    steps = parse_steps((directory / f"{name}.md").read_text(encoding="utf-8"))
    numbers = [step.n for step in steps]
    if not steps:
        raise PstackError(
            f"the playbook {name} has no numbered steps, so there is nothing to keep."
        )
    if len(set(numbers)) != len(numbers):
        raise PstackError(f"the playbook {name} numbers its steps {numbers}, with a number twice.")
    return name, steps


def open_record(playbook: str, task: str) -> Record:
    session = current_session()
    if not task.strip():
        raise PstackError("the task is empty. Say the goal of the work in `--task`.")
    name, steps = read_steps(playbook)
    with locked(session):
        earlier = load_record(session)
        history: tuple[dict[str, Any], ...] = ()
        if earlier is not None:
            kept = {key: value for key, value in asdict(earlier).items() if key != "history"}
            history = (*earlier.history, kept)
        record = Record(
            session=session,
            playbook=name,
            task=task.strip(),
            opened_at=datetime.now(UTC).isoformat(timespec="seconds"),
            steps=tuple(steps),
            history=history,
        )
        save_record(record)
    return record


def mark_step(number: int, mark: Mark, text: str) -> Record:
    session = current_session()
    kept = text.strip()
    if not kept:
        word = "note" if mark == "done" else "reason"
        raise PstackError(f"the {word} is empty. Say what shows the step is {mark}.")
    with locked(session):
        record = require_record(session)
        known = [step.n for step in record.steps]
        if number not in known:
            raise PstackError(
                f"there is no step {number}. The steps are {', '.join(str(n) for n in known)}."
            )
        steps = tuple(
            replace(step, mark=mark, note=kept) if step.n == number else step
            for step in record.steps
        )
        record = replace(record, steps=steps)
        save_record(record)
    return record


def say(text: str) -> None:
    sys.stdout.write(text + "\n")


def describe(record: Record) -> str:
    lines = [f"Session {record.session}, playbook {record.playbook}, task: {record.task}"]
    for step in record.steps:
        mark = "open" if step.mark is None else step.mark
        note = f" -- {step.note}" if step.note else ""
        lines.append(f"{first_line(step)}   [{mark}]{note}")
    still = unfinished(record)
    lines.append(
        f"Open: {', '.join(str(n) for n in still)}." if still else "Every step is done or skipped."
    )
    return "\n".join(lines)


def describe_open(record: Record) -> str:
    lines = [
        f"Opened pstack for session {record.session}: playbook {record.playbook}, task: "
        f"{record.task}",
        "Mark each step as the work goes, with "
        '`uv run python -m devgates.pstack done <n> --note "<what shows it>"`, '
        '`skip <n> --reason "<why>"`, or `later <n> --reason "<why it happens at or after the '
        'merge>"`. `devgates.merge` refuses while a step has no mark.',
        "",
        *(step.text for step in record.steps),
    ]
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m devgates.pstack")
    commands = parser.add_subparsers(dest="command", required=True)
    open_parser = commands.add_parser("open", help="Keep the steps of a playbook for this session.")
    open_parser.add_argument("playbook")
    open_parser.add_argument("--task", required=True)
    done_parser = commands.add_parser("done", help="Mark a step done.")
    done_parser.add_argument("step", type=int)
    done_parser.add_argument("--note", required=True)
    skip_parser = commands.add_parser("skip", help="Skip a step, and say why.")
    skip_parser.add_argument("step", type=int)
    skip_parser.add_argument("--reason", required=True)
    later_parser = commands.add_parser(
        "later", help="Mark a step that happens at or after the merge, and say why."
    )
    later_parser.add_argument("step", type=int)
    later_parser.add_argument("--reason", required=True)
    commands.add_parser("status", help="Print the steps and their marks.")
    return parser


def run_command(arguments: argparse.Namespace) -> int:
    if arguments.command == "open":
        say(describe_open(open_record(arguments.playbook, arguments.task)))
    elif arguments.command == "done":
        say(describe(mark_step(arguments.step, "done", arguments.note)))
    elif arguments.command == "skip":
        say(describe(mark_step(arguments.step, "skipped", arguments.reason)))
    elif arguments.command == "later":
        say(describe(mark_step(arguments.step, "later", arguments.reason)))
    else:
        say(describe(require_record(current_session())))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    try:
        return run_command(arguments)
    except (PstackError, RecordError) as error:
        sys.stderr.write(f"refused: {error}\n")
        return REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
