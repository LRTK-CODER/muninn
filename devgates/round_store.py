import os
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from devgates.paths import gates_home
from devgates.round_model import (
    Manifest,
    Verdict,
    manifest_from_json,
    manifest_to_json,
    verdict_from_json,
    verdict_to_json,
)


class RefusedError(Exception):
    """A command that will not go on. Its text says why and names what to call instead."""


@dataclass(frozen=True, slots=True)
class RoundPaths:
    name: str

    @property
    def directory(self) -> Path:
        return gates_home() / "rounds" / self.name

    @property
    def rule(self) -> Path:
        return self.directory / "rule.md"

    @property
    def manifest(self) -> Path:
        return self.directory / "manifest.json"

    @property
    def verdict(self) -> Path:
        return self.directory / "verdict.json"

    @property
    def read_text(self) -> Path:
        return self.directory / "read.txt"

    @property
    def slots(self) -> Path:
        return self.directory / "slots"

    @property
    def lock(self) -> Path:
        return self.directory / "start.lock"

    @property
    def ended(self) -> Path:
        return self.directory / "ended.txt"

    @property
    def result(self) -> Path:
        return self.directory / "result.md"

    @property
    def posted(self) -> Path:
        return self.directory / "posted.txt"


def write_atomically(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def load_manifest(paths: RoundPaths) -> Manifest:
    if not paths.manifest.is_file():
        raise RefusedError(
            f"No round named {paths.name!r} is frozen. "
            "Freeze its rule first: python -m devgates.round freeze <rule.md>."
        )
    return manifest_from_json(paths.manifest.read_text(encoding="utf-8"))


def save_manifest(paths: RoundPaths, manifest: Manifest) -> None:
    write_atomically(paths.manifest, manifest_to_json(manifest))


def load_verdict(paths: RoundPaths) -> Verdict | None:
    if not paths.verdict.is_file():
        return None
    return verdict_from_json(paths.verdict.read_text(encoding="utf-8"))


def save_verdict(paths: RoundPaths, verdict: Verdict) -> None:
    write_atomically(paths.verdict, verdict_to_json(verdict))


def describe_verdict(verdict: Verdict) -> str:
    lines = [f"Verdict: {verdict.result}"]
    lines += [f"- {reason}" for reason in verdict.reasons]
    lines += [f"{metric} = {value}" for metric, value in verdict.metrics.items()]
    return "\n".join(lines)


def process_is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _holder(path: Path) -> tuple[int, str] | None:
    try:
        words = path.read_text(encoding="utf-8").split()
    except OSError:
        return None
    if len(words) == 2 and words[0].isdigit():
        return int(words[0]), words[1]
    return None


def _live_holder(path: Path) -> tuple[int, str] | None:
    holder = _holder(path)
    if holder is not None and holder[0] != os.getpid() and process_is_alive(holder[0]):
        return holder
    return None


def _take(paths: RoundPaths, doing: str) -> None:
    """Make the lock file by linking a complete file to its name: the link fails when the lock
    exists, and a lock that exists always holds its owner."""
    mine = paths.lock.with_name(f"start.lock.{os.getpid()}")
    write_atomically(mine, f"{os.getpid()} {doing}")
    try:
        os.link(mine, paths.lock)
    finally:
        mine.unlink(missing_ok=True)


def _refuse_held(paths: RoundPaths, holder: tuple[int, str]) -> RefusedError:
    pid, doing = holder
    return RefusedError(
        f"Round {paths.name} is being {doing} by process {pid} already. "
        f"Wait for it to end. python -m devgates.round status {paths.name} shows where it is."
    )


def _break_stale(paths: RoundPaths) -> None:
    """Move a lock whose owner is gone out of the way. If the lock turns out to be a live one that
    another process made meanwhile, put it back and refuse."""
    broken = paths.lock.with_name(f"start.lock.stale-{os.getpid()}")
    try:
        paths.lock.replace(broken)
    except FileNotFoundError:
        return
    live = _live_holder(broken)
    if live is not None:
        with suppress(FileExistsError):
            os.link(broken, paths.lock)
        broken.unlink(missing_ok=True)
        raise _refuse_held(paths, live)
    broken.unlink(missing_ok=True)


@contextmanager
def round_lock(paths: RoundPaths, doing: str) -> Iterator[None]:
    """One command at a time decides things about a round. `doing` is "started" or "read"."""
    for _ in range(5):
        try:
            _take(paths, doing)
        except FileExistsError:
            live = _live_holder(paths.lock)
            if live is not None:
                raise _refuse_held(paths, live) from None
            _break_stale(paths)
            continue
        break
    else:
        raise RefusedError(f"Round {paths.name} could not be locked. Try again.")
    try:
        yield
    finally:
        if _holder(paths.lock) == (os.getpid(), doing):
            paths.lock.unlink(missing_ok=True)
