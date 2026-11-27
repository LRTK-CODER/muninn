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
    """The newest round that names the branch in `merge_gate.branch`. `commit_patch_id` is the
    patch id outside documents of the measured commit, or None when it cannot be told."""

    name: str
    frozen_at: str
    verdict: Literal["pass", "fail", "none"] | None
    commit: str | None
    commit_patch_id: str | None


@dataclass(frozen=True, slots=True)
class MergeFacts:
    title: str
    branch: str
    head: str
    files: tuple[ChangedFile, ...]
    head_patch_id: str
    checks: ChecksRecord | None
    reviews: tuple[ReviewRecord, ...]
    only_tests_commits: tuple[OnlyTestsCommit, ...]
    round: RoundFact | None = None
    existing_flows: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Refusal:
    rule: str
    reason: str
    do: str
