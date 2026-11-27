import os
import subprocess
from pathlib import Path

PROGRAM_VARIABLE = "DEVGATES_GH"


class GhError(Exception):
    pass


def gh(*arguments: str, cwd: Path | None = None) -> str:
    """Run gh and return what it printed. A test names another program in DEVGATES_GH."""
    program = os.environ.get(PROGRAM_VARIABLE, "gh")
    result = subprocess.run(
        [program, *arguments], cwd=cwd, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        said = result.stderr.strip() or f"exit code {result.returncode}"
        raise GhError(f"gh {' '.join(arguments)}: {said}")
    return result.stdout
