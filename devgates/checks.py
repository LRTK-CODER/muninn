import shlex
import subprocess
import sys
from pathlib import Path

from devgates.merge_git import GitError, head_commit, is_clean, toplevel
from devgates.merge_model import CheckResult, ChecksRecord
from devgates.merge_records import now, write_checks

COMMANDS: tuple[tuple[str, ...], ...] = (
    ("uv", "run", "ruff", "check"),
    ("uv", "run", "ruff", "format", "--check"),
    ("uv", "run", "mypy", "--strict"),
    ("uv", "run", "lint-imports"),
    ("uv", "run", "pytest"),
)


def last_line(output: str) -> str:
    kept = [line for line in output.splitlines() if line.strip()]
    return kept[-1].strip() if kept else ""


def run_command(command: tuple[str, ...], folder: Path) -> tuple[CheckResult, str]:
    text = shlex.join(command)
    try:
        done = subprocess.run(
            command,
            cwd=folder,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as error:
        said = f"could not start: {error}"
        return CheckResult(text, 127, said), f"$ {text}\n{said}\n"
    output = done.stdout + done.stderr
    return CheckResult(text, done.returncode, last_line(output)), f"$ {text}\n{output}\n"


def main() -> int:
    try:
        folder = toplevel(Path.cwd())
        if not is_clean(folder):
            sys.stderr.write(
                "refused: the worktree has uncommitted changes, so a record would not be about "
                "the commit. Commit or stash them, then run `uv run python -m devgates.checks`.\n"
            )
            return 2
        commit = head_commit(folder)
    except GitError as error:
        sys.stderr.write(f"refused: {error}\n")
        return 2
    results = []
    transcript = []
    for command in COMMANDS:
        result, output = run_command(command, folder)
        results.append(result)
        transcript.append(output)
        verdict = "passed" if result.exit_code == 0 else f"FAILED (exit {result.exit_code})"
        sys.stdout.write(f"{verdict}: {result.command}: {result.last_line}\n")
    record = ChecksRecord(commit=commit, at=now(), results=tuple(results))
    path = write_checks(record, "".join(transcript))
    failed = [result for result in results if result.exit_code != 0]
    sys.stdout.write(f"record: {path}\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
