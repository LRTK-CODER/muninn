import functools
import json
import os
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, ConfigDict, Field

from muninn.flow.tools import SandboxError, SourceSandbox

MAX_ATTACHED_CHARACTERS = 200_000


@dataclass(frozen=True, slots=True)
class Root:
    """A host folder that the agents see at `prefix`, such as `/target`."""

    prefix: str
    host: Path
    writable: bool


class Attachment(BaseModel):
    """A file, or a range of its lines, whose text muninn appends to a sub-agent's prompt."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str = Field(description="A file under one of the folders, such as /target/app.py.")
    start_line: int | None = Field(
        default=None, description="First line to attach, 1-based. Leave it out to start at line 1."
    )
    end_line: int | None = Field(
        default=None, description="Last line to attach. Leave it out to end at the last line."
    )


class Folders:
    """The folders the agents of an audit see. A path that names none of the roots is refused.

    Reads never leave the root a path names. Writes go only to a writable root, never to the root
    itself, never through `..`, and never to a place that resolves outside the root. The tool
    calls of one reply run at the same time, so writes and edits take turns. A file is replaced
    whole: a reader sees the old text or the new one, and a write that fails leaves the old one.
    """

    def __init__(self, roots: Sequence[Root]) -> None:
        self._roots = {root.prefix: (root, SourceSandbox(root.host, root.prefix)) for root in roots}
        self._writing = threading.Lock()

    @property
    def prefixes(self) -> list[str]:
        return list(self._roots)

    @property
    def writable_prefixes(self) -> list[str]:
        return [prefix for prefix, (root, _) in self._roots.items() if root.writable]

    def list_files(self, path: str) -> str:
        _, sandbox, inside = self._split(path)
        return sandbox.list_files(inside)

    def read_file(self, path: str, start_line: int = 1, end_line: int | None = None) -> str:
        _, sandbox, inside = self._split(path)
        return sandbox.read_file(inside, start_line, end_line)

    def grep(self, pattern: str, path: str) -> str:
        _, sandbox, inside = self._split(path)
        return sandbox.grep(pattern, inside)

    def text(self, path: str) -> str:
        _, sandbox, inside = self._split(path)
        return sandbox.text(inside)

    def write_file(self, path: str, content: str) -> str:
        target = self._writable(path)
        with self._writing:
            target.parent.mkdir(parents=True, exist_ok=True)
            _write(target, content)
        return f"wrote {len(content)} characters to {path}"

    def edit_file(self, path: str, old_string: str, new_string: str) -> str:
        def replace(text: str) -> str:
            found = text.count(old_string) if old_string else 0
            if found != 1:
                raise SandboxError(
                    f"old_string occurs {found} times in {path!r}; it must occur exactly once"
                )
            return text.replace(old_string, new_string, 1)

        self.rewrite_file(path, replace)
        return f"edited {path}"

    def rewrite_file(self, path: str, transform: Callable[[str], str]) -> str:
        """Replace an existing file's text with `transform` of it, and return the new text.

        The file is read and written under the same lock as every other write, so no write lands
        between the two. When `transform` raises, the file is unchanged.
        """
        target = self._writable(path)
        with self._writing:
            if not target.is_file():
                raise SandboxError(f"{path!r} is not an existing file")
            rewritten = transform(target.read_text(encoding="utf-8", newline=""))
            _write(target, rewritten)
        return rewritten

    def _split(self, path: str) -> tuple[Root, SourceSandbox, str]:
        for prefix, (root, sandbox) in self._roots.items():
            if path == prefix or path.startswith(prefix + "/"):
                return root, sandbox, path[len(prefix) :].lstrip("/") or "."
        raise SandboxError(f"{path!r} is not under {_listed(self.prefixes)}")

    def _writable(self, path: str) -> Path:
        root, _, inside = self._split(path)
        if not root.writable:
            raise SandboxError(
                f"{path!r} is read-only; write under {_listed(self.writable_prefixes)}"
            )
        if ".." in inside.split("/"):
            raise SandboxError(f"{path!r} goes through '..'")
        base = root.host.resolve()
        target = (base / inside).resolve()
        if target == base:
            raise SandboxError(f"{path!r} is the folder {root.prefix} itself, not a file in it")
        if not target.is_relative_to(base):
            raise SandboxError(f"{path!r} leads outside {root.prefix}")
        if target.is_dir():
            raise SandboxError(f"{path!r} is a directory")
        return target


def _write(target: Path, content: str) -> None:
    temporary = target.with_name(f".muninn-write-{uuid4().hex}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        temporary.replace(target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _listed(prefixes: Sequence[str]) -> str:
    return ", ".join(prefixes) or "no folder"


def attached_text(folders: Folders, attachments: Sequence[Attachment]) -> str:
    """The text to append to a prompt: each attached file, or its line range, unchanged.

    Each one sits inside a marker that names its path and range. Raises SandboxError for a path the
    folders refuse, a range the file does not have, or a total above MAX_ATTACHED_CHARACTERS.
    """
    parts: list[str] = []
    for attachment in attachments:
        text = folders.text(attachment.path)
        marker = f"path={json.dumps(attachment.path)}"
        if attachment.start_line is not None or attachment.end_line is not None:
            lines = text.splitlines(keepends=True)
            start = 1 if attachment.start_line is None else attachment.start_line
            end = len(lines) if attachment.end_line is None else attachment.end_line
            if not 1 <= start <= end <= len(lines):
                raise SandboxError(
                    f"lines {start}-{end} are not in {attachment.path!r}, "
                    f"which has {len(lines)} lines"
                )
            text = "".join(lines[start - 1 : end])
            marker += f' lines="{start}-{end}"'
        parts.append(f"\n\n<attached {marker}>\n{text}\n</attached>")
    appended = "".join(parts)
    if len(appended) > MAX_ATTACHED_CHARACTERS:
        raise SandboxError(
            f"the attachments are {len(appended):,} characters, and one spawn_subagent call may "
            f"attach at most {MAX_ATTACHED_CHARACTERS:,}; attach a line range of the file instead"
        )
    return appended


def read_tools(folders: Folders) -> list[BaseTool]:
    where = _listed(folders.prefixes)
    return [
        reply_tool(
            folders.list_files,
            f"List the entries of a directory under {where}. Directories end with a slash.",
        ),
        reply_tool(
            folders.read_file,
            f"Read a text file under {where}, with 1-based line numbers. "
            "Use start_line and end_line to read a range.",
        ),
        reply_tool(
            folders.grep,
            f"Search a file, or the files under a directory, under {where} with a Python regular "
            "expression. Returns path:line:text for each match.",
        ),
    ]


def write_tools(folders: Folders) -> list[BaseTool]:
    where = _listed(folders.writable_prefixes)
    return [
        reply_tool(
            folders.write_file,
            f"Write a whole text file under {where}, replacing it if it exists. "
            "Missing parent folders are created.",
        ),
        reply_tool(
            folders.edit_file,
            f"In a text file under {where}, replace the one exact occurrence of old_string with "
            "new_string. old_string must occur exactly once.",
        ),
    ]


def reply_tool(function: Callable[..., str], description: str) -> BaseTool:
    """A tool for `function`. A refusal or a failed file operation comes back as `error: ...`."""

    @functools.wraps(function)
    def replying(**kwargs: object) -> str:
        try:
            return function(**kwargs)
        except (SandboxError, ValueError) as error:
            return f"error: {error}"
        except OSError as error:
            return f"error: {kwargs.get('path')!r}: {error.strerror or type(error).__name__}"

    return StructuredTool.from_function(
        func=replying, name=function.__name__, description=description
    )
