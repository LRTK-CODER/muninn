from datetime import datetime
from pathlib import Path

from devgates.merge_git import exists_at, has_ref, merge_base_of_commits, patch_id_outside_documents
from devgates.merge_model import ChangedFile, RoundFact
from devgates.merge_records import RecordError
from devgates.paths import gates_home
from devgates.round_model import Manifest, Verdict, manifest_from_json, verdict_from_json

FLOWS = "src/muninn/flows/"


def _read_round(directory: Path) -> tuple[Manifest, Verdict | None]:
    try:
        manifest = manifest_from_json((directory / "manifest.json").read_text(encoding="utf-8"))
        path = directory / "verdict.json"
        verdict = verdict_from_json(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise RecordError(f"the round in {directory} cannot be read: {error!r}") from error
    return manifest, verdict


def _frozen(manifest: Manifest) -> datetime:
    try:
        return datetime.fromisoformat(manifest.frozen_at)
    except ValueError as error:
        raise RecordError(
            f"round {manifest.name} has a frozen_at that is not ISO 8601: {error}"
        ) from error


def newest_round_fact(repo: Path, base_oid: str, branch: str) -> RoundFact | None:
    """The newest round, by frozen_at, whose rule names the branch in merge_gate."""
    naming = [
        found
        for directory in sorted((gates_home() / "rounds").glob("*/manifest.json"))
        if (found := _read_round(directory.parent))[0].rule.merge_branch == branch
    ]
    if not naming:
        return None
    manifest, verdict = max(naming, key=lambda found: _frozen(found[0]))
    commit = manifest.commit
    patch_id = None
    if commit is not None and has_ref(repo, commit):
        patch_id = patch_id_outside_documents(
            repo, merge_base_of_commits(repo, base_oid, commit), commit
        )
    return RoundFact(
        name=manifest.name,
        frozen_at=manifest.frozen_at,
        verdict=verdict.result if verdict else None,
        commit=commit,
        commit_patch_id=patch_id,
    )


def existing_flows_touched(
    repo: Path, base_tip: str, files: tuple[ChangedFile, ...]
) -> tuple[str, ...]:
    """The bundled flows the diff changes, left out when the folder is not at the tip of the base
    branch: a pull request that adds a flow is not asked for a round. The merge base would take a
    flow that main gained after the branch was cut for a new one."""
    names = dict.fromkeys(
        file.path[len(FLOWS) :].split("/", 1)[0]
        for file in files
        if file.path.startswith(FLOWS) and "/" in file.path[len(FLOWS) :]
    )
    return tuple(name for name in names if exists_at(repo, base_tip, f"{FLOWS}{name}"))
