import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from benchmarks.scoring.answers import Case
from benchmarks.scoring.authorization import AuthorizationCase
from benchmarks.scoring.vulnerabilities import VulnerabilityCase
from muninn.adapters.source_snapshot import GIT_DIR_NAME, tree_sha256


class SourceFetchError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class FetchedSource:
    tree: Path
    content_sha256: str


def sources_dir(home: Path) -> Path:
    return home / "benchmarks" / "sources"


@dataclass(frozen=True, slots=True)
class _Pin:
    label: str
    repository: str | None
    commit: str | None
    path: str


def fetch_source(case: Case | AuthorizationCase, home: Path) -> FetchedSource:
    """Clone the case's source at its pinned commit and keep it under its content hash.

    The tree is kept only if its hash equals the answer's `snapshot`. When the answer is pinned by
    commit instead, the checked-out commit must equal that commit, and the computed hash is
    returned so it can be recorded in the answer.
    """
    kept = _kept_tree(case, home)
    if kept is not None:
        return kept
    origin = case.answers.origin
    pin = _Pin(f"case {case.id}", origin.repository, origin.commit, origin.path)
    return _fetch(pin, home, lambda computed: _verify(case, computed))


def fetch_vulnerability_source(case: VulnerabilityCase, home: Path) -> FetchedSource:
    """Clone the repository at the commit its answers pin, and keep it under its content hash.

    The answers pin a commit and no content hash, so the computed hash is only returned.
    """
    answers = case.answers
    pin = _Pin(f"case {case.id}", answers.repo_url, answers.commit_sha, "")
    return _fetch(pin, home, lambda computed: None)


def _fetch(pin: _Pin, home: Path, verify: Callable[[str], None]) -> FetchedSource:
    if pin.repository is None or pin.commit is None:
        raise SourceFetchError(f"{pin.label} has no repository and commit to fetch")
    relative = PurePosixPath(pin.path)
    if relative.is_absolute() or ".." in relative.parts:
        raise SourceFetchError(f"{pin.label}: origin.path must stay inside the repository")
    root = sources_dir(home)
    root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".fetch-", dir=root))
    try:
        checkout = work / "checkout"
        _git(work, "clone", "--quiet", "--no-checkout", pin.repository, str(checkout))
        _git(checkout, "checkout", "--quiet", "--detach", pin.commit)
        if _git(checkout, "rev-parse", "HEAD") != pin.commit:
            raise SourceFetchError(f"{pin.label}: checked out a commit other than the pin")
        service = checkout.joinpath(*relative.parts)
        if not service.is_dir() or not service.resolve().is_relative_to(checkout.resolve()):
            raise SourceFetchError(f"{pin.label}: {pin.path!r} is not a directory there")
        tree = work / "tree"
        shutil.copytree(service, tree, symlinks=True, ignore=_ignore_top_level_git(service))
        computed = tree_sha256(tree)
        verify(computed)
        return _install(tree, root / computed, computed)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _kept_tree(case: Case | AuthorizationCase, home: Path) -> FetchedSource | None:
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


def _verify(case: Case | AuthorizationCase, computed: str) -> None:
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
