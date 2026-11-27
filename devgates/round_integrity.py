import hashlib
from collections.abc import Mapping
from pathlib import Path

from devgates.gh import GhError
from devgates.paths import main_checkout
from devgates.round_model import Manifest
from devgates.round_post import Comment, fetch_comment, sha256_text
from devgates.round_store import RefusedError


def resolve(file_name: str) -> Path:
    """A file named in a rule is found from the main checkout, unless its path is absolute."""
    return main_checkout() / file_name


def hash_file(file_name: str) -> str | None:
    path = resolve(file_name)
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def files_of_rule(script: str, also: tuple[str, ...], baseline: str | None) -> tuple[str, ...]:
    named = [script, *also, *([baseline] if baseline else [])]
    return tuple(dict.fromkeys(named))


def current_hashes(manifest: Manifest) -> dict[str, str | None]:
    return {name: hash_file(name) for name in manifest.files}


def integrity_problems(
    manifest: Manifest, comment: Comment, hashes: Mapping[str, str | None]
) -> list[str]:
    """Pure: what changed since the freeze."""
    problems: list[str] = []
    if comment.updated_at != comment.created_at:
        problems.append(
            f"The rule comment {manifest.comment_url} was edited after the freeze "
            f"(created {comment.created_at}, updated {comment.updated_at})."
        )
    if sha256_text(comment.body) != manifest.body_sha256:
        problems.append(
            f"The text of the rule comment {manifest.comment_url} is not the frozen text."
        )
    if comment.created_at != manifest.frozen_at:
        problems.append(
            f"The rule comment was created at {comment.created_at}, "
            f"not at the frozen {manifest.frozen_at}."
        )
    for name, frozen in manifest.files.items():
        now = hashes.get(name)
        if now is None:
            problems.append(f"The file {name} named by the rule is gone.")
        elif now != frozen:
            problems.append(f"The file {name} named by the rule changed after the freeze.")
    return problems


def check_integrity(manifest: Manifest) -> list[str]:
    """What changed since the freeze. A comment that cannot be read is no finding: nothing was
    checked, so the command is refused and decides nothing."""
    try:
        comment = fetch_comment(manifest.comment_id)
    except GhError as error:
        raise RefusedError(
            f"The rule comment cannot be read from GitHub, so nothing was checked and nothing "
            f"was decided or stored. Try again when GitHub can be reached. {error}"
        ) from error
    return integrity_problems(manifest, comment, current_hashes(manifest))
