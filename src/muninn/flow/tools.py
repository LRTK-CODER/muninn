import functools
import re
import sys
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from langchain_core.tools import BaseTool, StructuredTool

MAX_LIST_ENTRIES = 500
MAX_READ_LINES = 2000
MAX_READ_CHARS = 100_000
MAX_GREP_MATCHES = 200
EXCERPT_CHUNK_CHARACTERS = 65_536
UNSENDABLE_MARK = "  [muninn: not UTF-8]"
UNSENDABLE_NOTE = (
    "... muninn: a line marked [muninn: not UTF-8] holds a name that is not UTF-8. "
    "Each character that cannot be sent is written as a \\uXXXX escape. "
    "Use the name as it is written there, without the mark, to open it."
)
_SURROGATE = re.compile(r"[\ud800-\udfff]")
_BAD_BYTE_ESCAPE = re.compile(r"\\u[dD][cC]([89a-fA-F][0-9a-fA-F])")


class SandboxError(Exception):
    pass


class ExcerptTooLongError(SandboxError):
    pass


@dataclass(frozen=True, slots=True)
class Excerpt:
    """The wanted lines of a file, unchanged.

    `line_count` is the number of lines in the file.
    """

    text: str
    line_count: int


class SourceSandbox:
    """Read-only file access confined to one directory tree.

    `mount` is the path the tree is shown at: replies name a file as `mount/<path in the tree>`.
    With no mount they name it by its path in the tree.
    """

    def __init__(self, root: Path, mount: str = "") -> None:
        self._root = root.resolve()
        self._mount = mount

    def list_files(self, path: str = ".") -> str:
        directory = self._resolve(path)
        if not directory.is_dir():
            raise SandboxError(f"{self._shown(path)!r} is not a directory")
        entries = sorted(directory.iterdir(), key=lambda entry: entry.name)
        lines = [
            entry.name + "/" if self._is_folder(entry) else entry.name
            for entry in entries[:MAX_LIST_ENTRIES]
        ]
        if len(entries) > MAX_LIST_ENTRIES:
            lines.append(f"... {len(entries) - MAX_LIST_ENTRIES} more entries")
        return "\n".join(lines) or "(empty directory)"

    def read_file(self, path: str, start_line: int = 1, end_line: int | None = None) -> str:
        file = self._resolve(path)
        if not file.is_file():
            raise SandboxError(f"{self._shown(path)!r} is not a file")
        if start_line < 1 or (end_line is not None and end_line < start_line):
            raise SandboxError("line range must satisfy 1 <= start_line <= end_line")
        wanted_last = start_line + MAX_READ_LINES - 1
        if end_line is not None:
            wanted_last = min(end_line, wanted_last)
        out: list[str] = []
        size = 0
        cut = False
        total = 0
        try:
            for batch in _line_batches(file):
                first = total + 1
                total += len(batch)
                if cut or total < start_line or first > wanted_last:
                    continue
                low = max(start_line, first)
                high = min(wanted_last, total)
                for number, text in enumerate(batch[low - first : high - first + 1], start=low):
                    size += len(str(number)) + len(text) + 3
                    if size > MAX_READ_CHARS:
                        out.append(f"... output cut at line {number - 1}; read the next range")
                        cut = True
                        break
                    out.append(f"{number}: {text}")
        except UnicodeDecodeError:
            raise SandboxError(f"{self._shown(path)!r} is not a UTF-8 text file") from None
        header = f"{self._shown(path)} ({total} lines)"
        return "\n".join([header, *out]) if out else f"{header}\n(no lines in range)"

    def grep(self, pattern: str, path: str = ".") -> str:
        try:
            expression = re.compile(pattern)
        except re.error as error:
            raise SandboxError(f"invalid regular expression: {error}") from error
        start = self._resolve(path)
        files = [start] if start.is_file() else sorted(self._walk(start))
        matches: list[str] = []
        for file in files:
            room = MAX_GREP_MATCHES - len(matches)
            found: list[str] = []
            seen = 0
            try:
                for batch in _line_batches(file):
                    if len(found) < room:
                        for number, line in enumerate(batch, start=seen + 1):
                            if len(found) < room and expression.search(line):
                                found.append(f"{number}:{line}")
                    seen += len(batch)
            except UnicodeDecodeError:
                continue
            shown = self._shown(file.relative_to(self._root).as_posix())
            matches.extend(f"{shown}:{match}" for match in found)
            if len(matches) >= MAX_GREP_MATCHES:
                matches.append(f"... stopped after {MAX_GREP_MATCHES} matches")
                return "\n".join(matches)
        return "\n".join(matches) or "(no matches)"

    def excerpt(self, path: str, start: int, end: int | None, room: int) -> Excerpt:
        """Lines `start` to `end` (to the last line when `end` is None) of a UTF-8 file.

        Lines break where `str.splitlines` breaks them, as in `read_file`. The file is read in
        chunks to its end, so a file with bytes that are not UTF-8 anywhere is refused for every
        range, and the text of lines outside the range is not kept. Raises ExcerptTooLongError as
        soon as the wanted text is longer than `room` characters. A range that is not within the
        file gives no text and the file's line count.
        """
        file = self._resolve(path)
        if not file.is_file():
            raise SandboxError(f"{self._shown(path)!r} is not a file")
        try:
            with file.open(encoding="utf-8", newline="") as handle:
                return _excerpt(handle, start, end, room)
        except UnicodeDecodeError:
            raise SandboxError(f"{self._shown(path)!r} is not a UTF-8 text file") from None

    def line_count(self, path: str) -> int | None:
        try:
            file = self._resolve(path)
        except (SandboxError, OSError, ValueError):
            return None
        if not file.is_file():
            return None
        try:
            return sum(map(len, _line_batches(file)))
        except UnicodeDecodeError:
            return None

    def _resolve(self, path: str) -> Path:
        candidate = _resolved(self._root / path)
        if candidate is not None:
            if not candidate.is_relative_to(self._root):
                raise SandboxError(
                    f"{self._shown(path)!r} is outside {self._mount or 'the project source'}"
                )
            if _exists(candidate):
                return candidate
        restored = with_bad_bytes_restored(path)
        if restored != path and (found := self._existing_inside(restored)) is not None:
            return found
        raise SandboxError(f"{self._shown(path)!r} does not exist")

    def _existing_inside(self, path: str) -> Path | None:
        candidate = _resolved(self._root / path)
        if candidate is not None and candidate.is_relative_to(self._root) and _exists(candidate):
            return candidate
        return None

    def is_directory(self, path: str) -> bool:
        return self._resolve(path).is_dir()

    def _shown(self, path: str) -> str:
        if not self._mount:
            return path
        inside = path.strip("/")
        return self._mount if inside in ("", ".") else f"{self._mount}/{inside}"

    def _is_folder(self, entry: Path) -> bool:
        resolved = entry.resolve()
        return resolved.is_relative_to(self._root) and resolved.is_dir()

    def _walk(self, directory: Path) -> list[Path]:
        found: list[Path] = []
        for entry in directory.rglob("*"):
            resolved = entry.resolve()
            if resolved.is_file() and resolved.is_relative_to(self._root):
                found.append(entry)
        return found


def _excerpt(handle: TextIO, start: int, end: int | None, room: int) -> Excerpt:
    wanted = start >= 1 and (end is None or end >= start)
    first = start if wanted else 1
    last = (sys.maxsize if end is None else end) if wanted else 0
    kept: list[str] = []
    size = 0
    number = 1
    unfinished = ""
    while True:
        chunk = handle.read(EXCERPT_CHUNK_CHARACTERS)
        finished = (unfinished + chunk).splitlines(keepends=True)
        unfinished = finished.pop() if finished and chunk else ""
        low = max(first, number)
        high = min(last, number + len(finished) - 1)
        if low <= high:
            taken = finished[low - number : high - number + 1]
            kept.extend(taken)
            size += sum(map(len, taken))
        number += len(finished)
        if not chunk:
            return Excerpt("".join(kept), number - 1)
        if first <= number <= last:
            held = size + len(unfinished)
        else:
            unfinished = unfinished[-1:]
            held = size
        if held > room:
            raise ExcerptTooLongError


def _line_batches(file: Path) -> Iterator[list[str]]:
    """The lines of a UTF-8 file as `str.splitlines` breaks them, handed out in batches.

    Raises UnicodeDecodeError, wherever in the file the bad byte is.
    """
    with file.open(encoding="utf-8") as handle:
        while batch := handle.readlines(EXCERPT_CHUNK_CHARACTERS):
            # readlines stops once the total reaches the hint: only the last line can exceed it
            if len(batch[-1]) > EXCERPT_CHUNK_CHARACTERS:
                oversized = batch.pop().splitlines()
                if batch:
                    yield "".join(batch).splitlines()
                yield oversized
            else:
                yield "".join(batch).splitlines()


def sendable(reply: str) -> str:
    """The reply as the model request can carry it.

    A file name that is not UTF-8 reaches Python as a name with lone surrogates, which the HTTP
    client cannot encode. Each such character is written as a `\\uXXXX` escape, its line gets a
    mark at the end, and a closing line explains the mark. A reply with no such character comes
    back as the same string, without a copy.
    """
    if _SURROGATE.search(reply) is None:
        return reply
    lines = [
        _SURROGATE.sub(_escaped, line) + UNSENDABLE_MARK if _SURROGATE.search(line) else line
        for line in reply.split("\n")
    ]
    return "\n".join([*lines, UNSENDABLE_NOTE])


def _resolved(path: Path) -> Path | None:
    try:
        return path.resolve()
    except (OSError, ValueError):
        return None


def _exists(path: Path) -> bool:
    try:
        return path.exists()
    except (OSError, ValueError):
        return False


def with_bad_bytes_restored(path: str) -> str:
    """The path with each `\\udcXX` escape (XX from 80 to ff) turned back into its character.

    A name with bytes that are not UTF-8 reaches Python with one lone surrogate, U+DC80 to U+DCFF,
    for each such byte. `sendable` writes those as escapes, and this undoes it, so the spelling
    that a reply shows can be used to open the entry. Other backslash text stays as it is.
    """
    return _BAD_BYTE_ESCAPE.sub(_restored, path)


def _restored(found: re.Match[str]) -> str:
    return chr(0xDC00 + int(found.group(1), 16))


def _escaped(found: re.Match[str]) -> str:
    return f"\\u{ord(found.group()):04x}"


def _reporting_errors(function: Callable[..., str]) -> Callable[..., str]:
    @functools.wraps(function)
    def wrapper(*args: object, **kwargs: object) -> str:
        try:
            return sendable(function(*args, **kwargs))
        except SandboxError as error:
            return sendable(f"error: {error}")

    return wrapper


def build_tools(sandbox: SourceSandbox, names: Sequence[str]) -> list[BaseTool]:
    available: dict[str, tuple[Callable[..., str], str]] = {
        "list_files": (
            sandbox.list_files,
            "List the entries of a directory in the project source.",
        ),
        "read_file": (
            sandbox.read_file,
            "Read a file in the project source, with 1-based line numbers. "
            "Use start_line and end_line to read a range.",
        ),
        "grep": (
            sandbox.grep,
            "Search the project source with a Python regular expression. "
            "Returns path:line:text for each match.",
        ),
    }
    return [
        StructuredTool.from_function(
            func=_reporting_errors(function), name=name, description=description
        )
        for name, (function, description) in ((n, available[n]) for n in names)
    ]
