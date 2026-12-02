from dataclasses import dataclass
from typing import Literal

ReviewOutcome = Literal["reviewed", "usage_limit", "failed"]


@dataclass(frozen=True, slots=True)
class CheckResult:
    command: str
    exit_code: int
    last_line: str


@dataclass(frozen=True, slots=True)
class ChecksRecord:
    commit: str
    at: str
    results: tuple[CheckResult, ...]


@dataclass(frozen=True, slots=True)
class ReviewRecord:
    number: int
    branch: str
    head: str
    patch_id: str
    at: str
    exit_code: int
    first_line: str
    outcome: ReviewOutcome
    reason: str


@dataclass(frozen=True, slots=True)
class ChangedFile:
    path: str
    added: int
    deleted: int


@dataclass(frozen=True, slots=True)
class OnlyTestsCommit:
    sha: str
    files: tuple[str, ...]
    fails: bool
    could_not_run: str = ""


@dataclass(frozen=True, slots=True)
class RoundFact:
    """The newest round that names the branch in `merge_gate.branch`. `same_code` tells whether the
    measured commit has the code of the head outside documents, or is None when the measured
    commit is not in the repository."""

    name: str
    frozen_at: str
    verdict: Literal["pass", "fail", "none"] | None
    commit: str | None
    same_code: bool | None


@dataclass(frozen=True, slots=True)
class PstackFact:
    """The pstack record of the session that runs the merge: whether it exists, and the steps that
    are neither done nor skipped, each as a line that names it."""

    session: str
    recorded: bool
    open_steps: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MergeFacts:
    """`other_code_reviews` holds the numbers of the review records whose head has other code
    outside documents than the head of the pull request."""

    title: str
    branch: str
    head: str
    files: tuple[ChangedFile, ...]
    checks: ChecksRecord | None
    reviews: tuple[ReviewRecord, ...]
    only_tests_commits: tuple[OnlyTestsCommit, ...]
    other_code_reviews: frozenset[int] = frozenset()
    round: RoundFact | None = None
    existing_flows: tuple[str, ...] = ()
    pstack: PstackFact | None = None


@dataclass(frozen=True, slots=True)
class Refusal:
    rule: str
    reason: str
    do: str
