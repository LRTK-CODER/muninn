import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from devgates.gh import GhError, gh
from devgates.merge_git import (
    GitError,
    changed_files,
    exists_at,
    fetch_base,
    first_author_date,
    git,
    has_ref,
    merge_base_of_commits,
    same_code,
    toplevel,
)
from devgates.merge_model import MergeFacts, OnlyTestsCommit, PstackFact, Refusal
from devgates.merge_records import RecordError, made_since, read_checks, read_reviews
from devgates.merge_round import existing_flows_touched, main_tip, newest_round_fact
from devgates.merge_rules import decide, is_fix, notices
from devgates.paths import gates_home
from devgates.pstack import (
    SESSION_VARIABLE,
    first_line,
    load_record,
    unfinished_before_delivery,
)

UV_VARIABLE = "DEVGATES_UV"
PULL_REQUEST_FIELDS = "number,title,headRefName,headRefOid,baseRefName,baseRefOid"
REASON_LINES = 5
ALLOWED_EXTRA_ARGUMENTS = ("--delete-branch", "-d")


@dataclass(frozen=True, slots=True)
class PullRequest:
    number: int
    title: str
    branch: str
    head: str
    base: str
    base_oid: str


def read_pull_request(reference: str) -> PullRequest:
    raw = json.loads(gh("pr", "view", reference, "--json", PULL_REQUEST_FIELDS))
    return PullRequest(
        number=raw["number"],
        title=raw["title"],
        branch=raw["headRefName"],
        head=raw["headRefOid"],
        base=raw["baseRefName"],
        base_oid=raw["baseRefOid"],
    )


def ensure_head(repo: Path, pull_request: PullRequest) -> None:
    if has_ref(repo, pull_request.head):
        return
    git(repo, "fetch", "origin", f"pull/{pull_request.number}/head")
    if not has_ref(repo, pull_request.head):
        raise GitError(f"the head commit {pull_request.head[:12]} is not in this repository")


def ensure_base(repo: Path, pull_request: PullRequest) -> None:
    if has_ref(repo, pull_request.base_oid):
        return
    fetch_base(repo, pull_request.base)
    if not has_ref(repo, pull_request.base_oid):
        raise GitError(
            f"the base commit {pull_request.base_oid[:12]} of {pull_request.base} is not in this "
            "repository and `git fetch origin` did not bring it"
        )


def is_test_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return (
        path.startswith("tests/")
        and name.endswith(".py")
        and (name.startswith("test_") or name.endswith("_test.py"))
    )


def commits_of_only_tests(
    repo: Path, base_commit: str, head: str
) -> list[tuple[str, tuple[str, ...]]]:
    shas = git(repo, "rev-list", "--reverse", "--no-merges", f"{base_commit}..{head}").split()
    found = []
    for sha in shas:
        raw = git(repo, "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "-z", sha)
        files = tuple(name for name in raw.split("\0") if name)
        if files and all(name.startswith("tests/") for name in files):
            found.append((sha, files))
    return found


SUITE_TAG = re.compile(r"<testsuite\b[^>]*>")
COUNT = re.compile(r'\b(failures|errors)="(\d+)"')


def reported_failures(report: Path) -> int | None:
    """The failures and errors that pytest wrote in its JUnit file, or None when there is no file
    that says so. The file is written by the code under test, so it is read as text and never
    handed to an XML parser."""
    if not report.exists():
        return None
    suites = SUITE_TAG.findall(report.read_text(errors="replace"))
    if not suites:
        return None
    return sum(int(number) for suite in suites for _, number in COUNT.findall(suite))


def run_tests_at(repo: Path, sha: str, files: tuple[str, ...], saved: Path) -> OnlyTestsCommit:
    """Run the test files in a detached worktree at the commit. The commit fails only when pytest
    wrote a report with a failure or an error in it. A run that wrote none (uv could not make its
    cache, the shell could not start) says nothing about the tests."""
    folder = Path(tempfile.mkdtemp(prefix="devgates-fail-first-"))
    report = saved.with_suffix(".xml")
    saved.parent.mkdir(parents=True, exist_ok=True)
    report.unlink(missing_ok=True)
    git(repo, "worktree", "add", "--quiet", "--detach", str(folder), sha)
    try:
        done = subprocess.run(
            [
                os.environ.get(UV_VARIABLE, "uv"),
                "run",
                "pytest",
                f"--junitxml={report}",
                *files,
            ],
            cwd=folder,
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        git(repo, "worktree", "remove", "--force", str(folder))
        shutil.rmtree(folder, ignore_errors=True)
    output = done.stdout + done.stderr
    saved.write_text(f"$ uv run pytest {' '.join(files)}\n(exit {done.returncode})\n{output}")
    failures = reported_failures(report)
    if failures is None:
        tail = "\n".join([line for line in output.splitlines() if line.strip()][-REASON_LINES:])
        reason = f"pytest wrote no report (exit {done.returncode}): {tail}"
        return OnlyTestsCommit(sha, files, fails=False, could_not_run=reason)
    return OnlyTestsCommit(sha, files, fails=failures > 0)


def only_tests_facts(
    repo: Path, pull_request: PullRequest, base_commit: str
) -> tuple[OnlyTestsCommit, ...]:
    """Only a fix is asked for a failing test, and one commit that fails ends the search."""
    if not is_fix(pull_request.title):
        return ()
    facts = []
    for sha, files in commits_of_only_tests(repo, base_commit, pull_request.head):
        tests = tuple(name for name in files if is_test_file(name) and exists_at(repo, sha, name))
        saved = gates_home() / "fail-first" / f"{pull_request.head}-{sha[:12]}.txt"
        found = (
            run_tests_at(repo, sha, tests, saved)
            if tests
            else OnlyTestsCommit(sha, files, fails=False)
        )
        facts.append(found)
        if found.fails:
            break
    return tuple(facts)


def pstack_fact() -> PstackFact | None:
    """None when the merge is not run from a Claude Code session: a person at a terminal has no
    record to show."""
    session = os.environ.get(SESSION_VARIABLE)
    if not session:
        return None
    record = load_record(session)
    if record is None:
        return PstackFact(session, recorded=False)
    still = set(unfinished_before_delivery(record))
    return PstackFact(
        session,
        recorded=True,
        open_steps=tuple(
            f"step {step.n} ({first_line(step)})" for step in record.steps if step.n in still
        ),
    )


def build_facts(repo: Path, pull_request: PullRequest, base_commit: str) -> MergeFacts:
    files = changed_files(repo, base_commit, pull_request.head)
    reviews = made_since(
        read_reviews(pull_request.branch),
        first_author_date(repo, base_commit, pull_request.head),
    )
    return MergeFacts(
        title=pull_request.title,
        branch=pull_request.branch,
        head=pull_request.head,
        files=files,
        checks=read_checks(pull_request.head),
        reviews=reviews,
        only_tests_commits=(),
        other_code_reviews=frozenset(
            record.number
            for record in reviews
            if not has_ref(repo, record.head)
            or not same_code(repo, pull_request.base_oid, record.head, pull_request.head)
        ),
        round=newest_round_fact(
            repo, pull_request.base_oid, pull_request.head, pull_request.branch
        ),
        existing_flows=existing_flows_touched(repo, main_tip(repo), files),
        pstack=pstack_fact(),
    )


def decision(repo: Path, pull_request: PullRequest) -> tuple[MergeFacts, list[Refusal]]:
    """The cheap rules first. The tests of a commit are run only when every other rule passed, so a
    refused pull request runs none of its own code."""
    ensure_head(repo, pull_request)
    ensure_base(repo, pull_request)
    base_commit = merge_base_of_commits(repo, pull_request.base_oid, pull_request.head)
    facts = build_facts(repo, pull_request, base_commit)
    refusals = decide(facts, tests_run=False)
    if refusals:
        return facts, refusals
    facts = replace(facts, only_tests_commits=only_tests_facts(repo, pull_request, base_commit))
    return facts, decide(facts)


def split_arguments(argv: list[str]) -> tuple[str, list[str]]:
    cut = argv.index("--") if "--" in argv else len(argv)
    own, extra = argv[:cut], argv[cut + 1 :]
    if len(own) != 1:
        raise SystemExit("usage: python -m devgates.merge <PR> [-- <extra gh pr merge arguments>]")
    return own[0], extra


def main(argv: list[str] | None = None) -> int:
    reference, extra = split_arguments(sys.argv[1:] if argv is None else argv)
    refused = [argument for argument in extra if argument not in ALLOWED_EXTRA_ARGUMENTS]
    if refused:
        sys.stderr.write(
            f"refused: the argument(s) {' '.join(refused)} cannot be passed to `gh pr merge`. "
            f"The only extra arguments allowed are {' and '.join(ALLOWED_EXTRA_ARGUMENTS)}. "
            "Nothing was read and nothing was merged.\n"
        )
        return 2
    try:
        pull_request = read_pull_request(reference)
        facts, refusals = decision(toplevel(Path.cwd()), pull_request)
    except (GhError, GitError, RecordError, KeyError, json.JSONDecodeError) as error:
        sys.stderr.write(f"could not read the pull request: {error}\n")
        return 2
    if refusals:
        for refusal in refusals:
            sys.stderr.write(
                f"refused [{refusal.rule}]: {refusal.reason}\n  to fix: {refusal.do}\n"
            )
        sys.stderr.write("`gh pr merge` was not called.\n")
        return 1
    for notice in notices(facts):
        sys.stdout.write(f"{notice}\n")
    try:
        printed = gh(
            "pr",
            "merge",
            str(pull_request.number),
            "--squash",
            "--match-head-commit",
            facts.head,
            *extra,
        )
    except GhError as error:
        sys.stderr.write(f"{error}\n")
        return 2
    sys.stdout.write(printed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
