import functools
import json
import os
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, ConfigDict, Field

from muninn.flow.tools import (
    Excerpt,
    ExcerptTooLongError,
    SandboxError,
    SourceSandbox,
    sendable,
)

MAX_ATTACHED_CHARACTERS = 200_000


@dataclass(frozen=True, slots=True)
class Root:
    """A host folder that the agents see at `prefix`, such as `/target`."""

    prefix: str
    host: Path
    writable: bool


class Attachment(BaseModel):
    """A file, a range of its lines, or a folder, whose text muninn appends to a sub-agent's
    prompt. A folder gives the list of its entries."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str = Field(
        description="A file, or a folder, under one of the folders, such as /target/app.py. "
        "A folder attaches the list of its entries, not the text of its files."
    )
    start_line: int | None = Field(
        default=None, description="First line to attach, 1-based. Leave it out to start at line 1."
    )
    end_line: int | None = Field(
        default=None,
        description="Last line to attach. Leave it out to end at the last line. "
        "A line past the end of the file attaches up to the last line.",
    )


@dataclass(frozen=True, slots=True)
class Attached:
    """The text to append to a prompt, and what muninn did differently from the attachments."""

    text: str
    notes: tuple[str, ...]


class Folders:
    """The folders the agents of an audit see. A path that names none of the roots is refused.

    Reads never leave the root a path names. Writes go only to a writable root, never to the root
    itself, never through `..`, and never to a place that resolves outside the root. The tool
    calls of one reply run at the same time, so writes and edits take turns. A file is replaced
    whole: a reader sees the old text or the new one, and a write that fails leaves the old one.

    `refused_writes` maps a path to the reason `write_file` and `edit_file` give for refusing it.
    The refusal holds for the same file under any spelling of its path. It does not bind
    `rewrite_file`, which is how muninn's own tools change such a file.
    """

    def __init__(
        self, roots: Sequence[Root], refused_writes: Mapping[str, str] | None = None
    ) -> None:
        self._roots = {root.prefix: (root, SourceSandbox(root.host, root.prefix)) for root in roots}
        self._writing = threading.RLock()
        self._refused = dict(refused_writes or {})

    @property
    def prefixes(self) -> list[str]:
        return list(self._roots)

    @property
    def writable_prefixes(self) -> list[str]:
        return [prefix for prefix, (root, _) in self._roots.items() if root.writable]

    def list_files(self, path: str) -> str:
        _, sandbox, inside = self._split(path)
        return sandbox.list_files(inside)

    def is_directory(self, path: str) -> bool:
        _, sandbox, inside = self._split(path)
        return sandbox.is_directory(inside)

    def names_same_file(self, path: str, other: str) -> bool:
        """Whether the two paths name the same file, under any spelling of either. A path that
        names none of the roots names no file."""
        try:
            roots = [self._split(name) for name in (path, other)]
        except SandboxError:
            return False
        first, second = ((root.host.resolve() / inside).resolve() for root, _, inside in roots)
        return first.parent == second.parent and first.name.casefold() == second.name.casefold()

    def read_file(self, path: str, start_line: int = 1, end_line: int | None = None) -> str:
        _, sandbox, inside = self._split(path)
        return sandbox.read_file(inside, start_line, end_line)

    def grep(self, pattern: str, path: str) -> str:
        _, sandbox, inside = self._split(path)
        return sandbox.grep(pattern, inside)

    def excerpt(self, path: str, start: int, end: int | None, room: int) -> Excerpt:
        _, sandbox, inside = self._split(path)
        return sandbox.excerpt(inside, start, end, room)

    def write_file(self, path: str, content: str) -> str:
        target = self._writable(path)
        self._refuse_if_kept(target)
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

        self._refuse_if_kept(self._writable(path))
        self.rewrite_file(path, replace)
        return f"edited {path}"

    def rewrite_file(
        self, path: str, transform: Callable[[str], str], *, create: bool = False
    ) -> str:
        """Replace an existing file's text with `transform` of it, and return the new text.

        With `create`, a file that is not there yet counts as empty text and is made. The file is
        read and written under the same lock as every other write, so no write lands between the
        two. The lock can be taken again inside `transform`, to change a second file in the same
        step. When `transform` raises, the file is unchanged, or still not there.
        """
        target = self._writable(path)
        with self._writing:
            if target.is_file():
                text = target.read_text(encoding="utf-8", newline="")
            elif create and not target.exists():
                text = ""
            else:
                raise SandboxError(f"{path!r} is not an existing file")
            rewritten = transform(text)
            _write(target, rewritten)
        return rewritten

    def _split(self, path: str) -> tuple[Root, SourceSandbox, str]:
        for prefix, (root, sandbox) in self._roots.items():
            if path == prefix or path.startswith(prefix + "/"):
                return root, sandbox, path[len(prefix) :].lstrip("/") or "."
        raise SandboxError(f"{path!r} is not under {_listed(self.prefixes)}")

    def _refuse_if_kept(self, target: Path) -> None:
        for kept, reason in self._refused.items():
            root, _, inside = self._split(kept)
            held = (root.host.resolve() / inside).resolve()
            for path in (target, *target.parents):
                if path.parent == held.parent and path.name.casefold() == held.name.casefold():
                    raise SandboxError(reason)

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


def _attached(marker: str, text: str) -> str:
    return f"\n\n<attached {marker}>\n{text}\n</attached>"


def _too_long() -> SandboxError:
    return SandboxError(
        f"the attachments are more than the {MAX_ATTACHED_CHARACTERS:,} characters that one "
        "spawn_subagent call may attach; attach a line range of the file instead"
    )


def attached_text(folders: Folders, attachments: Sequence[Attachment]) -> Attached:
    """The text to append to a prompt: each attached file, or its line range, unchanged.

    Each one sits inside a marker that names its path and range. A range that ends past the last
    line is cut at the last line, and a folder gives the list of its entries; each of these adds a
    note. Raises SandboxError for a path the folders refuse, a file that is not UTF-8 text, a range
    that starts outside the file, or a total above MAX_ATTACHED_CHARACTERS. A file is read in
    chunks to its end, or until the limit is passed.
    """
    parts: list[str] = []
    notes: list[str] = []
    used = 0
    for attachment in attachments:
        marker = f"path={json.dumps(attachment.path)}"
        if folders.is_directory(attachment.path):
            marker += " folder"
            body = folders.list_files(attachment.path)
            try:
                body.encode("utf-8")
            except UnicodeEncodeError:
                raise SandboxError(
                    f"{attachment.path!r} has an entry whose name is not UTF-8, "
                    "so its list cannot be attached"
                ) from None
            notes.append(
                f"{attachment.path!r} is a folder, so the list of its entries was attached, "
                "not the text of its files"
            )
        else:
            start = 1 if attachment.start_line is None else attachment.start_line
            room = MAX_ATTACHED_CHARACTERS - used - len(_attached(marker, ""))
            try:
                excerpt = folders.excerpt(attachment.path, start, attachment.end_line, room)
            except ExcerptTooLongError:
                raise _too_long() from None
            body = excerpt.text
            if attachment.start_line is not None or attachment.end_line is not None:
                count = excerpt.line_count
                end = count if attachment.end_line is None else attachment.end_line
                if count == 0 and start == 1:
                    notes.append(f"{attachment.path!r} is empty")
                else:
                    if not 1 <= start <= count or end < start:
                        raise SandboxError(
                            f"lines {start}-{end} are not in {attachment.path!r}, "
                            f"which has {count} lines"
                        )
                    if end > count:
                        end = count
                        notes.append(
                            f"attached lines {start}-{end} of {attachment.path!r}, "
                            f"which has {count} lines"
                        )
                    marker += f' lines="{start}-{end}"'
        part = _attached(marker, body)
        parts.append(part)
        used += len(part)
        if used > MAX_ATTACHED_CHARACTERS:
            raise _too_long()
    return Attached("".join(parts), tuple(notes))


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


def reply_tool(
    function: Callable[..., str],
    description: str,
    args_schema: type[BaseModel] | None = None,
) -> BaseTool:
    """A tool for `function`. A refusal or a failed file operation comes back as `error: ...`.
    Without `args_schema` the arguments are the parameters of `function`."""

    @functools.wraps(function)
    def replying(**kwargs: object) -> str:
        try:
            return sendable(function(**kwargs))
        except (SandboxError, ValueError) as error:
            return sendable(f"error: {error}")
        except OSError as error:
            return sendable(
                f"error: {kwargs.get('path')!r}: {error.strerror or type(error).__name__}"
            )

    return StructuredTool.from_function(
        func=replying,
        name=function.__name__,
        description=description,
        args_schema=args_schema,
    )
