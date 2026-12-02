import re
import shlex
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from devgates import checks
from devgates.documents import is_document
from devgates.merge_model import ChangedFile, MergeFacts, Refusal, ReviewRecord

REVIEW_LINE_THRESHOLD = 100
REVIEWED_PATHS = (
    "src/muninn/flows/",
    ".claude/hooks/",
    ".claude/settings.json",
    "devgates/",
)
FIX_TITLE = re.compile(r"fix(\([^)]*\))?!?:", re.IGNORECASE)
RUN_CHECKS = "run `uv run python -m devgates.checks` in a clean worktree at the head commit"
OPEN_PSTACK = (
    'run `uv run python -m devgates.pstack open <playbook> --task "<the goal>"` (the skill '
    "start-pstack says how to pick the playbook), then mark every step"
)
MARK_STEPS = (
    'mark each with `uv run python -m devgates.pstack done <n> --note "<what shows it>"` or '
    '`uv run python -m devgates.pstack skip <n> --reason "<why>"`, or, for a step that happens '
    'at or after the merge, `uv run python -m devgates.pstack later <n> --reason "<why>"`'
)
RUN_REVIEW = "run `uv run python -m devgates.review` in the worktree of the branch"


def is_fix(title: str) -> bool:
    return FIX_TITLE.match(title) is not None


def lines_outside_documents(files: tuple[ChangedFile, ...]) -> int:
    return sum(file.added + file.deleted for file in files if not is_document(file.path))


def review_needed(facts: MergeFacts) -> bool:
    touches = any(file.path.startswith(REVIEWED_PATHS) for file in facts.files)
    return touches or lines_outside_documents(facts.files) >= REVIEW_LINE_THRESHOLD


def reviewed(facts: MergeFacts) -> list[ReviewRecord]:
    return [record for record in facts.reviews if record.outcome == "reviewed"]


def stand_ins(facts: MergeFacts) -> list[ReviewRecord]:
    """Usage-limit records that came after the last review that ran and after the last failure of
    the setup. A limit hit before a review that ran stood in for nothing, and a failure after it
    shows the setup is broken, not only the quota."""
    last_settled = max(
        (record.number for record in facts.reviews if record.outcome != "usage_limit"), default=0
    )
    return [
        record
        for record in facts.reviews
        if record.outcome == "usage_limit" and record.number > last_settled
    ]


def checks_rule(facts: MergeFacts) -> Refusal | None:
    record = facts.checks
    if record is None or record.commit != facts.head:
        return Refusal(
            "checks",
            f"no record of the five checks for the head commit {facts.head[:12]}",
            RUN_CHECKS,
        )
    expected = [shlex.join(command) for command in checks.COMMANDS]
    seen = Counter(result.command for result in record.results)
    missing = [command for command in expected if seen[command] == 0]
    repeated = [command for command in expected if seen[command] > 1]
    unknown = [command for command in seen if command not in expected]
    failed = [result.command for result in record.results if result.exit_code != 0]
    problems = [
        f"{what}: {', '.join(commands)}"
        for what, commands in (
            ("missing", missing),
            ("more than once", repeated),
            ("not one of the five", unknown),
            ("did not pass", failed),
        )
        if commands
    ]
    if problems:
        return Refusal(
            "checks",
            f"the record of the checks at {facts.head[:12]} is not the five checks passing "
            f"({'; '.join(problems)})",
            RUN_CHECKS,
        )
    return None


def review_present_rule(facts: MergeFacts) -> Refusal | None:
    if review_needed(facts) and not facts.reviews:
        return Refusal(
            "review_present",
            "this diff needs a Codex review and the branch has no record of one",
            RUN_REVIEW,
        )
    return None


def review_again_rule(facts: MergeFacts) -> Refusal | None:
    if not review_needed(facts):
        return None
    only = reviewed(facts)
    if len(only) == 1 and only[0].number in facts.other_code_reviews and not stand_ins(facts):
        return Refusal(
            "review_again",
            f"the diff outside documents changed after the only review (record {only[0].number})",
            f"{RUN_REVIEW}, again",
        )
    return None


def review_failed_rule(facts: MergeFacts) -> Refusal | None:
    if not review_needed(facts) or not facts.reviews:
        return None
    if reviewed(facts) or stand_ins(facts):
        return None
    last = facts.reviews[-1]
    return Refusal(
        "review_failed",
        f"every review of this branch failed and none was stopped by a usage limit: "
        f"{one_line(last.reason)}",
        f"fix the setup (the model, the login, the Codex release), then {RUN_REVIEW}",
    )


def failing_test_rule(facts: MergeFacts) -> Refusal | None:
    if not is_fix(facts.title):
        return None
    if not facts.only_tests_commits:
        return Refusal(
            "failing_test",
            "a fix needs a commit that changes only files under tests/ and none exists",
            "commit the failing test on its own before the commit that fixes it",
        )
    if any(commit.fails for commit in facts.only_tests_commits):
        return None
    unrun = [commit for commit in facts.only_tests_commits if commit.could_not_run]
    if unrun:
        return Refusal(
            "failing_test",
            f"the tests of the commit {unrun[0].sha[:12]} could not be run, so nothing shows "
            f"that they fail: {one_line(unrun[0].could_not_run)}",
            "fix what stopped the run (see the output saved under fail-first/ in the records "
            "folder), then merge again",
        )
    shown = ", ".join(commit.sha[:12] for commit in facts.only_tests_commits)
    return Refusal(
        "failing_test",
        f"the tests changed in the commit(s) of only tests ({shown}) pass when run at that commit",
        "make the test fail at its own commit, before the fix",
    )


def round_verdict_rule(facts: MergeFacts) -> Refusal | None:
    found = facts.round
    if found is None:
        return None
    if found.verdict is None:
        return Refusal(
            "round_verdict",
            f"round {found.name} names this branch in merge_gate and has no verdict yet",
            f"run `uv run python -m devgates.round read {found.name}`",
        )
    if found.verdict != "pass":
        return Refusal(
            "round_verdict",
            f"round {found.name} decided {found.verdict}, and a branch it names is merged only on "
            "a pass",
            "do not merge; the owner may merge on GitHub without the verdict",
        )
    if found.commit is None or found.same_code is None:
        return Refusal(
            "round_verdict",
            f"round {found.name} passed, but its measured commit "
            f"{(found.commit or 'none')[:12]} is not in this repository, so nothing shows that "
            "the code is the code that was measured",
            "fetch the measured commit, or freeze a new round on the code of this branch",
        )
    if not found.same_code:
        return Refusal(
            "round_verdict",
            f"the code outside documents changed after round {found.name} measured "
            f"{found.commit[:12]}",
            "freeze a new round on the code of this branch and read its verdict",
        )
    return None


def flow_needs_round_rule(facts: MergeFacts) -> Refusal | None:
    if not facts.existing_flows or facts.round is not None:
        return None
    return Refusal(
        "flow_needs_round",
        f"this diff changes the bundled flow {', '.join(facts.existing_flows)}, and no round "
        f"names the branch {facts.branch}",
        "freeze a round whose rule has merge_gate.branch set to this branch, run it and read "
        "its verdict",
    )


def pstack_steps_rule(facts: MergeFacts) -> Refusal | None:
    found = facts.pstack
    if found is None:
        return None
    if not found.recorded:
        return Refusal(
            "pstack_steps",
            f"session {found.session} has not opened pstack, so no playbook step is marked",
            OPEN_PSTACK,
        )
    if found.open_steps:
        return Refusal(
            "pstack_steps",
            f"the playbook steps of session {found.session} that have no mark: "
            f"{'; '.join(found.open_steps)}",
            MARK_STEPS,
        )
    return None


@dataclass(frozen=True, slots=True)
class Rule:
    name: str
    check: Callable[[MergeFacts], Refusal | None]
    runs_code: bool = False


RULES: tuple[Rule, ...] = (
    Rule("pstack_steps", pstack_steps_rule),
    Rule("checks", checks_rule),
    Rule("review_present", review_present_rule),
    Rule("review_again", review_again_rule),
    Rule("review_failed", review_failed_rule),
    Rule("round_verdict", round_verdict_rule),
    Rule("flow_needs_round", flow_needs_round_rule),
    Rule("failing_test", failing_test_rule, runs_code=True),
)


def decide(facts: MergeFacts, *, tests_run: bool = True) -> list[Refusal]:
    """With `tests_run` false the rules that need the tests of the pull request to have run are
    left out."""
    return [
        refusal
        for rule in RULES
        if (tests_run or not rule.runs_code) and (refusal := rule.check(facts)) is not None
    ]


def notices(facts: MergeFacts) -> list[str]:
    if not review_needed(facts):
        return []
    return [f"Codex 리뷰 생략: {one_line(record.reason)}" for record in stand_ins(facts)]


def one_line(text: str) -> str:
    return " ".join(text.split())
