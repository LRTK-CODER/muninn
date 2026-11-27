import subprocess
from pathlib import Path

from devgates.round_store import RefusedError


def _git(checkout: Path, *arguments: str) -> str:
    try:
        done = subprocess.run(
            ["git", "-C", str(checkout), *arguments],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as error:
        raise RefusedError(f"git cannot be run in {checkout}: {error}") from error
    if done.returncode != 0:
        raise RefusedError(
            f"git {' '.join(arguments)} failed in {checkout}, so its commit is not known: "
            f"{done.stderr.strip()}"
        )
    return done.stdout


def measured_commit(checkout: Path) -> str:
    """The commit of a checkout that has no uncommitted change. Anything else is refused, so that
    the commit named for a round is the code that ran."""
    if _git(checkout, "status", "--porcelain").strip():
        raise RefusedError(
            f"The checkout {checkout} has uncommitted changes, so the code that would run is not "
            "a commit. Commit them, or start from a clean checkout of the commit to measure."
        )
    return _git(checkout, "rev-parse", "HEAD").strip()
