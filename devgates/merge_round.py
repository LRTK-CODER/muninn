from datetime import datetime
from pathlib import Path

from devgates.merge_git import (
    GitError,
    exists_at,
    fetch_base,
    has_ref,
    resolve_base,
    same_code,
)
from devgates.merge_model import ChangedFile, RoundFact
from devgates.merge_records import RecordError
from devgates.paths import gates_home
from devgates.round_model import Manifest, Verdict, manifest_from_json, verdict_from_json

FLOWS = "src/muninn/flows/"
MAIN = "main"


def _read_manifest(directory: Path) -> Manifest:
    try:
        return manifest_from_json((directory / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise RecordError(f"the round in {directory} cannot be read: {error!r}") from error


def _read_verdict(directory: Path) -> Verdict | None:
    path = directory / "verdict.json"
    try:
        return verdict_from_json(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise RecordError(
            f"the verdict of the round in {directory} cannot be read: {error!r}"
        ) from error


def _frozen(manifest: Manifest) -> datetime:
    try:
        return datetime.fromisoformat(manifest.frozen_at)
    except ValueError as error:
        raise RecordError(
            f"round {manifest.name} has a frozen_at that is not ISO 8601: {error}"
        ) from error


def _round_directories() -> list[Path]:
    """A folder that is not there means no rounds. One that cannot be listed is an error, because
    `glob` would give nothing for it and a round that decided fail would be left out."""
    rounds = gates_home() / "rounds"
    try:
        if not rounds.exists():
            return []
        return sorted(path for path in rounds.iterdir() if (path / "manifest.json").is_file())
    except OSError as error:
        raise RecordError(
            f"the folder of the rounds {rounds} cannot be listed: {error!r}"
        ) from error


def newest_round_fact(repo: Path, base_oid: str, head: str, branch: str) -> RoundFact | None:
    """The newest round whose rule names the branch in merge_gate: by frozen_at, which has whole
    seconds, and within the same second by the id of the rule comment, which GitHub counts up."""
    manifests = [(directory, _read_manifest(directory)) for directory in _round_directories()]
    naming = [found for found in manifests if found[1].rule.merge_branch == branch]
    if not naming:
        return None
    directory, manifest = max(naming, key=lambda found: (_frozen(found[1]), found[1].comment_id))
    verdict = _read_verdict(directory)
    commit = manifest.commit
    same = None
    if commit is not None and has_ref(repo, commit):
        same = same_code(repo, base_oid, commit, head)
    return RoundFact(
        name=manifest.name,
        frozen_at=manifest.frozen_at,
        verdict=verdict.result if verdict else None,
        commit=commit,
        same_code=same,
    )


def main_tip(repo: Path) -> str:
    """The remote's `main`, fetched. A flow is a bundled flow when it is on main, whatever branch
    the pull request targets."""
    fetch_base(repo, MAIN)
    tip = resolve_base(repo, MAIN)
    if not has_ref(repo, tip):
        raise GitError(f"{tip} is not in this repository, so the bundled flows cannot be told")
    return tip


def existing_flows_touched(
    repo: Path, main_ref: str, files: tuple[ChangedFile, ...]
) -> tuple[str, ...]:
    """The bundled flows the diff changes, left out when the folder is not at the tip of main: a
    pull request that adds a flow is not asked for a round. The merge base would take a flow that
    main gained after the branch was cut for a new one, and the base of a follow-up pull request
    would take a flow its parent branch adds."""
    names = dict.fromkeys(
        file.path[len(FLOWS) :].split("/", 1)[0]
        for file in files
        if file.path.startswith(FLOWS) and "/" in file.path[len(FLOWS) :]
    )
    return tuple(name for name in names if exists_at(repo, main_ref, f"{FLOWS}{name}"))
