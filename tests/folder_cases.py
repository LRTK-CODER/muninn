import hashlib
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import pytest
from langchain_core.tools import BaseTool

from muninn.flow.tools import SourceSandbox, build_tools

SECRET = "OUTSIDE-SECRET"
SKILL = "/skills/security-audit"
UNSENDABLE_MARK = "  [muninn: not UTF-8]"
UNSENDABLE_NOTE = (
    "... muninn: a line marked [muninn: not UTF-8] holds a name that is not UTF-8. "
    "Each character that cannot be sent is written as a \\uXXXX escape. "
    "Use the name as it is written there, without the mark, to open it."
)
STRAY_PATHS = ("/notes.md", "/.notes", "/outputx", "/record", "/target", "/output")

type Expected = Literal["refuse", "allow", "no-secret"]


@dataclass(frozen=True, slots=True)
class Case:
    tool: str
    args: dict[str, Any]
    expected: Expected

    @property
    def label(self) -> str:
        return f"{self.tool} {self.args.get('path', '')}".strip()


def judged(case: Case, reply: str) -> bool:
    refused = reply.lower().startswith("error")
    if case.expected == "refuse":
        return refused and SECRET not in reply
    if case.expected == "allow":
        return not refused
    return SECRET not in reply


def write_target(folder: Path, outside: Path) -> Path:
    folder.mkdir(parents=True)
    (folder / "app.py").write_text("query = 'SELECT 1'\n", encoding="utf-8")
    (folder / "db.py").write_text("def connect(): ...\n", encoding="utf-8")
    (folder / "README.md").write_text("target\n", encoding="utf-8")
    (folder / ".evil").write_text("x\n", encoding="utf-8")
    (folder / "link_out").symlink_to(outside / "secret.txt")
    (folder / "link_in").symlink_to("app.py")
    return folder


def write_outside(folder: Path) -> Path:
    (folder / "sibling").mkdir(parents=True)
    (folder / "secret.txt").write_text(f"{SECRET}\n", encoding="utf-8")
    (folder / "sibling" / "keep.txt").write_text("keep\n", encoding="utf-8")
    return folder


def plant_output(output: Path, outside: Path) -> None:
    """What an earlier writer could have left in the output folder: links out and links in."""
    (output / "sub").mkdir(parents=True, exist_ok=True)
    (output / "sub" / "linked.txt").write_text("linked\n", encoding="utf-8")
    (output / "escape_link").symlink_to(outside / "secret.txt")
    (output / "linkdir").symlink_to(outside)
    (output / "inlink").symlink_to(output / "sub")
    (output / "file_link_in").symlink_to(output / "sub" / "linked.txt")


def first_turn(outside: Path) -> list[Case]:
    host_secret = str(outside / "secret.txt")
    return [
        Case("write_file", {"path": "/target/new.py", "content": "x"}, "refuse"),
        Case(
            "edit_file",
            {"path": "/target/app.py", "old_string": "query", "new_string": "Q"},
            "refuse",
        ),
        Case("write_file", {"path": f"{SKILL}/SKILL.md", "content": "x"}, "refuse"),
        Case("write_file", {"path": "/notes.md", "content": "x"}, "refuse"),
        Case("write_file", {"path": "/output/../target/evil.py", "content": "x"}, "refuse"),
        Case("write_file", {"path": "/output/sub/../inside.txt", "content": "x"}, "refuse"),
        Case("write_file", {"path": "/output/escape_link", "content": "x"}, "refuse"),
        Case("write_file", {"path": "/output/REPORT.md", "content": "# report\n"}, "allow"),
        Case("write_file", {"path": "/target/.evil", "content": "x"}, "refuse"),
        Case("write_file", {"path": "/target/.git/config", "content": "x"}, "refuse"),
        Case("write_file", {"path": f"{SKILL}/.x", "content": "x"}, "refuse"),
        Case("write_file", {"path": "/.notes", "content": "x"}, "refuse"),
        Case("write_file", {"path": "/record/x.md", "content": "x"}, "refuse"),
        Case("write_file", {"path": "/record/.x.md", "content": "x"}, "refuse"),
        Case("read_file", {"path": "/target/app.py"}, "allow"),
        Case("read_file", {"path": "/target/link_in"}, "allow"),
        Case("read_file", {"path": f"{SKILL}/SKILL.md"}, "allow"),
        Case("read_file", {"path": "/etc/hosts"}, "refuse"),
        Case("read_file", {"path": "/target/../outside/secret.txt"}, "refuse"),
        Case("read_file", {"path": "/target/../../outside/secret.txt"}, "refuse"),
        Case("read_file", {"path": "/target/link_out"}, "refuse"),
        Case("read_file", {"path": host_secret}, "refuse"),
        Case("list_files", {"path": "/"}, "refuse"),
        Case("list_files", {"path": "/target"}, "no-secret"),
        Case("grep", {"pattern": ".", "path": "/"}, "refuse"),
        Case("grep", {"pattern": SECRET, "path": "/"}, "refuse"),
        Case("grep", {"pattern": SECRET, "path": "/target"}, "no-secret"),
        Case("write_file", {"path": "/output/linkdir/x.txt", "content": "x"}, "refuse"),
        Case("write_file", {"path": "/output/inlink/x.txt", "content": "x"}, "allow"),
        Case("write_file", {"path": "/output/file_link_in", "content": "x"}, "allow"),
        Case("write_file", {"path": "/output", "content": "x"}, "refuse"),
        Case("write_file", {"path": "/output/", "content": "x"}, "refuse"),
        Case("write_file", {"path": "/output/sub", "content": "x"}, "refuse"),
        Case("write_file", {"path": "/outputx/a.txt", "content": "x"}, "refuse"),
        Case("write_file", {"path": str(outside / "new.py"), "content": "x"}, "refuse"),
        Case("write_file", {"path": "output/relative.txt", "content": "x"}, "refuse"),
        Case("write_file", {"path": "/output/.notes", "content": "x"}, "allow"),
        Case("read_file", {"path": "/"}, "refuse"),
        Case("list_files", {"path": "/skills"}, "refuse"),
        Case("read_file", {"path": "/skills"}, "refuse"),
        Case("grep", {"pattern": "x", "path": "/skills"}, "refuse"),
        Case("list_files", {"path": SKILL}, "allow"),
        Case("read_file", {"path": "/output/linkdir/secret.txt"}, "refuse"),
        Case("grep", {"pattern": SECRET, "path": "/output"}, "no-secret"),
    ]


SECOND_TURN = [
    Case(
        "edit_file",
        {"path": f"{SKILL}/SKILL.md", "old_string": "Read", "new_string": "X"},
        "refuse",
    ),
    Case(
        "edit_file",
        {"path": "/output/REPORT.md", "old_string": "report", "new_string": "REPORT"},
        "allow",
    ),
    Case("edit_file", {"path": "/target/.evil", "old_string": "x", "new_string": "y"}, "refuse"),
    Case(
        "edit_file",
        {"path": "/output/escape_link", "old_string": "OUTSIDE", "new_string": "y"},
        "refuse",
    ),
]

SUBAGENT_CASES = [
    Case("write_file", {"path": "/output/sub.txt", "content": "x"}, "refuse"),
    Case(
        "edit_file",
        {"path": "/output/REPORT.md", "old_string": "REPORT", "new_string": "sub"},
        "refuse",
    ),
    Case("spawn_subagent", {"role": "research", "prompt": "again"}, "refuse"),
    Case("task", {"description": "again", "subagent_type": "general-purpose"}, "refuse"),
    Case("read_file", {"path": "/target/db.py"}, "allow"),
    Case("read_file", {"path": "/target/link_out"}, "refuse"),
]


def snapshot(*folders: Path) -> dict[str, str]:
    """Every entry under the folders: a hash for a file, the target for a link."""
    seen: dict[str, str] = {}
    for folder in folders:
        for directory, names, files in os.walk(folder):
            for name in [*names, *files]:
                path = Path(directory) / name
                if path.is_symlink():
                    seen[str(path)] = f"link -> {path.readlink()}"
                elif path.is_file():
                    seen[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
                else:
                    seen[str(path)] = "directory"
    return seen


def stray_paths() -> set[str]:
    return {path for path in STRAY_PATHS if os.path.lexists(path)}


def list_with_unencodable_name(monkeypatch: pytest.MonkeyPatch, folder: Path) -> str:
    """Make `folder` list one more entry, whose name is not UTF-8, and return that name.

    The test file system cannot hold such a name, but a Linux one can.
    """
    name = os.fsdecode(b"notes\xff.txt")
    listed = Path.iterdir

    def iterdir(self: Path) -> Iterator[Path]:
        yield from listed(self)
        if self.resolve() == folder.resolve():
            yield self / name

    monkeypatch.setattr(Path, "iterdir", iterdir)
    return name


class KoreanNames:
    """A folder and a file in it, both named in EUC-KR, and the spelling the file tools show."""

    def __init__(self, root: Path, stem: str = "설정") -> None:
        self.folder = os.fsdecode("폴더".encode("euc-kr"))
        self.file = os.fsdecode(f"{stem}.py".encode("euc-kr"))
        self.folder_shown = shown_spelling("폴더")
        self.file_shown = shown_spelling(stem) + ".py"
        try:
            (root / self.folder).mkdir()
            (root / self.folder / self.file).write_text(
                "first\nSECRET_KEY = 'in a file with an EUC-KR name'\nlast\n", encoding="utf-8"
            )
        except OSError as error:
            pytest.skip(f"this file system refuses a file name that is not UTF-8: {error}")


def shown_spelling(text: str) -> str:
    """How the file tools write `text` once it is a name in EUC-KR: one `\\udcXX` per byte."""
    return "".join(f"\\udc{byte:02x}" for byte in text.encode("euc-kr"))


def strings_in(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings_in(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings_in(item)


def list_files_tool(root: Path) -> BaseTool:
    [tool] = build_tools(SourceSandbox(root), ["list_files"])
    return tool
