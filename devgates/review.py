import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

from devgates.merge_git import (
    GitError,
    current_branch,
    fetch_base,
    head_commit,
    is_clean,
    merge_base,
    patch_id_outside_documents,
    toplevel,
)
from devgates.merge_model import ReviewOutcome, ReviewRecord
from devgates.merge_records import next_review_number, now, write_review

MODEL = "gpt-6.2-sol"
PROGRAM_VARIABLE = "DEVGATES_CODEX"
ACCOUNTS_VARIABLE = "DEVGATES_ORCA_CODEX_ACCOUNTS"
DEFAULT_ACCOUNTS = Path.home() / "Library" / "Application Support" / "orca" / "codex-accounts"
REASON_LINES = 5


def orca_home() -> Path | None:
    """The Codex home of the newest login Orca made. The shell of a Claude Code session does not
    set CODEX_HOME, and codex then reads an old ~/.codex that fails with 401."""
    accounts = Path(os.environ.get(ACCOUNTS_VARIABLE) or DEFAULT_ACCOUNTS)
    logins = sorted(accounts.glob("*/home/auth.json"), key=lambda path: path.stat().st_mtime)
    return logins[-1].parent if logins else None


def release_version(release: Path) -> tuple[int, ...]:
    found = re.match(r"\d+(\.\d+)*", release.name)
    return tuple(int(part) for part in found.group(0).split(".")) if found else ()


def newest_release(home: Path) -> Path | None:
    """The codex on PATH can be an old release that refuses the model."""
    releases = (home / "packages" / "standalone" / "releases").glob("*/bin/codex")
    ordered = sorted(releases, key=lambda path: release_version(path.parents[1]))
    return ordered[-1] if ordered else None


def codex_program(home: Path | None) -> str:
    named = os.environ.get(PROGRAM_VARIABLE)
    if named:
        return named
    newest = newest_release(home) if home else None
    return str(newest) if newest else "codex"


def classify(exit_code: int, output: str) -> tuple[ReviewOutcome, str]:
    lines = [line for line in output.splitlines() if line.strip()]
    if exit_code == 0 and lines:
        return "reviewed", ""
    reason = "\n".join(lines[-REASON_LINES:]) or f"codex printed nothing and exited {exit_code}"
    if "usage limit" in output.lower():
        return "usage_limit", reason
    return "failed", reason


def first_line(output: str) -> str:
    return next((line.strip() for line in output.splitlines() if line.strip()), "")


def run_codex(program: str, base: str, folder: Path, home: Path | None) -> tuple[int, str]:
    environment = dict(os.environ)
    if home:
        environment["CODEX_HOME"] = str(home)
    command = [program, "exec", "-m", MODEL, "-s", "read-only", "review", "--base", base]
    try:
        done = subprocess.run(
            command,
            cwd=folder,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
    except OSError as error:
        return 127, f"could not start {program}: {error}\n"
    return done.returncode, done.stdout


def refuse(reason: str) -> int:
    sys.stderr.write(f"refused: {reason}\n")
    return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m devgates.review")
    parser.add_argument("--base", default="main")
    base = parser.parse_args(argv).base
    try:
        folder = toplevel(Path.cwd())
        branch = current_branch(folder)
        if branch in ("HEAD", base):
            return refuse(
                f"the branch is {branch!r}. Run the review from the branch of the change."
            )
        if not is_clean(folder):
            return refuse(
                "the worktree has uncommitted changes, so the record would not match what was "
                "reviewed. Commit or stash them, then run `uv run python -m devgates.review`."
            )
        head = head_commit(folder)
        fetch_base(folder, base)
        patch_id = patch_id_outside_documents(folder, merge_base(folder, base, head), head)
    except GitError as error:
        return refuse(str(error))
    home = orca_home()
    exit_code, output = run_codex(codex_program(home), base, folder, home)
    outcome, reason = classify(exit_code, output)
    record = ReviewRecord(
        number=next_review_number(branch),
        branch=branch,
        head=head,
        patch_id=patch_id,
        at=now(),
        exit_code=exit_code,
        first_line=first_line(output),
        outcome=outcome,
        reason=reason,
    )
    path = write_review(record, output)
    sys.stdout.write(f"{outcome}: record {path}\n")
    if reason:
        sys.stdout.write(f"{reason}\n")
    return 0 if outcome == "reviewed" else 1


if __name__ == "__main__":
    sys.exit(main())
