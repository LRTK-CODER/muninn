import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from benchmarks.scoring.answers import Case
from muninn.adapters.source_snapshot import GIT_DIR_NAME, tree_sha256


class SourceFetchError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class FetchedSource:
    tree: Path
    content_sha256: str


def sources_dir(home: Path) -> Path:
    return home / "benchmarks" / "sources"


def fetch_source(case: Case, home: Path) -> FetchedSource:
    """Clone the case's source at its pinned commit and keep it under its content hash.

    The tree is kept only if its hash equals the answer's `snapshot`. When the answer is pinned by
    commit instead, the checked-out commit must equal that commit, and the computed hash is
    returned so it can be recorded in the answer.
    """
    kept = _kept_tree(case, home)
    if kept is not None:
        return kept
    origin = case.answers.origin
    if origin.repository is None or origin.commit is None:
        raise SourceFetchError(f"case {case.id} has no repository and commit to fetch")
    relative = PurePosixPath(origin.path)
    if relative.is_absolute() or ".." in relative.parts:
        raise SourceFetchError(f"case {case.id}: origin.path must stay inside the repository")
    root = sources_dir(home)
    root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".fetch-", dir=root))
    try:
        checkout = work / "checkout"
        _git(work, "clone", "--quiet", "--no-checkout", origin.repository, str(checkout))
        _git(checkout, "checkout", "--quiet", "--detach", origin.commit)
        if _git(checkout, "rev-parse", "HEAD") != origin.commit:
            raise SourceFetchError(f"case {case.id}: checked out a commit other than the pin")
        service = checkout.joinpath(*relative.parts)
        if not service.is_dir() or not service.resolve().is_relative_to(checkout.resolve()):
            raise SourceFetchError(f"case {case.id}: {origin.path!r} is not a directory there")
        tree = work / "tree"
        shutil.copytree(service, tree, symlinks=True, ignore=_ignore_top_level_git(service))
        computed = tree_sha256(tree)
        _verify(case, computed)
        return _install(tree, root / computed, computed)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _kept_tree(case: Case, home: Path) -> FetchedSource | None:
    snapshot = case.answers.snapshot
    if snapshot.kind != "content-sha256":
        return None
    kept = sources_dir(home) / snapshot.value
    if not kept.is_dir():
        return None
    if tree_sha256(kept) != snapshot.value:
        raise SourceFetchError(f"{kept} exists but its content hash differs")
    return FetchedSource(kept, snapshot.value)


def _install(tree: Path, destination: Path, computed: str) -> FetchedSource:
    try:
        tree.rename(destination)
    except OSError as error:
        if not destination.is_dir():
            raise
        if tree_sha256(destination) != computed:
            raise SourceFetchError(f"{destination} exists but its content hash differs") from error
    return FetchedSource(destination, computed)


def _verify(case: Case, computed: str) -> None:
    snapshot = case.answers.snapshot
    if snapshot.kind == "content-sha256" and snapshot.value != computed:
        raise SourceFetchError(
            f"case {case.id}: the source hashes to {computed}, but the answer pins {snapshot.value}"
        )
    if snapshot.kind == "commit" and snapshot.value != case.answers.origin.commit:
        raise SourceFetchError(f"case {case.id}: snapshot commit and origin.commit differ")


def _ignore_top_level_git(top: Path) -> Callable[[str, list[str]], list[str]]:
    def ignore(directory: str, names: list[str]) -> list[str]:
        return [GIT_DIR_NAME] if Path(directory) == top and GIT_DIR_NAME in names else []

    return ignore


def _git(directory: Path, *arguments: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise SourceFetchError("git is not installed")
    command = [
        git,
        "-c",
        "core.autocrlf=false",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
        *arguments,
    ]
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        done = subprocess.run(  # noqa: S603
            command, cwd=directory, env=environment, capture_output=True, text=True, check=True
        )
    except subprocess.CalledProcessError as error:
        raise SourceFetchError(f"git {arguments[0]} failed: {error.stderr.strip()}") from error
    return done.stdout.strip()
