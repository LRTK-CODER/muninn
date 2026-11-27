import os
import subprocess
from pathlib import Path

HOME_VARIABLE = "DEVGATES_HOME"


class LayoutError(Exception):
    pass


def main_checkout(start: Path | None = None) -> Path:
    """The main working folder of the repository, also when called from one of its worktrees."""
    found = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=start,
        capture_output=True,
        text=True,
        check=True,
    )
    store = Path(found.stdout.strip())
    if store.name != ".git":
        raise LayoutError(
            f"the git folder {store} is not inside a checkout, so the main checkout cannot be "
            f"told from here. Name the record folder in {HOME_VARIABLE}."
        )
    return store.parent


def gates_home() -> Path:
    """Where the gates keep their records. A test names another folder in DEVGATES_HOME."""
    override = os.environ.get(HOME_VARIABLE)
    return Path(override) if override else main_checkout() / ".audit" / "gates"
