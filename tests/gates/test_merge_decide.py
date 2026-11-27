import shlex
from dataclasses import replace

import pytest

from devgates import checks as checks_module
from devgates.merge_model import (
    ChangedFile,
    CheckResult,
    ChecksRecord,
    MergeFacts,
    OnlyTestsCommit,
    ReviewOutcome,
    ReviewRecord,
)
from devgates.merge_rules import RULES, decide, notices

HEAD = "a" * 40


def command_text(number: int) -> str:
    known = checks_module.COMMANDS
    return shlex.join(known[number]) if number < len(known) else f"check {number}"


def checks(*exit_codes: int, commit: str = HEAD) -> ChecksRecord:
    return ChecksRecord(
        commit=commit,
        at="2026-11-27T20:00:00+00:00",
        results=tuple(
            CheckResult(command_text(n), code, "done") for n, code in enumerate(exit_codes)
        ),
    )


def review(
    number: int,
    outcome: ReviewOutcome = "reviewed",
    patch_id: str = "p1",
    reason: str = "",
) -> ReviewRecord:
    return ReviewRecord(
        number=number,
        branch="feat/x",
        head=HEAD,
        patch_id=patch_id,
        at="2026-11-27T20:00:00+00:00",
        exit_code=0 if outcome == "reviewed" else 1,
        first_line="OpenAI Codex v0.167.0",
        outcome=outcome,
        reason=reason,
    )


def facts(**changes: object) -> MergeFacts:
    base = MergeFacts(
        title="feat(x): add the thing",
        branch="feat/x",
        head=HEAD,
        files=(ChangedFile("src/muninn/core/a.py", 10, 2),),
        head_patch_id="p1",
        checks=checks(0, 0, 0, 0, 0),
        reviews=(),
        only_tests_commits=(),
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def flow_change() -> tuple[ChangedFile, ...]:
    return (
        ChangedFile("src/muninn/flows/audit/flow.yaml", 100, 20),
        ChangedFile("src/muninn/flows/audit/notes.txt", 26, 0),
    )


def rules_refused(subject: MergeFacts) -> set[str]:
    return {refusal.rule for refusal in decide(subject)}


def test_every_requirement_is_one_named_entry_of_the_table() -> None:
    names = [rule.name for rule in RULES]

    assert len(names) == len(set(names)), "rule names are unique"
    assert {"checks", "review_present", "review_again", "review_failed", "failing_test"} <= set(
        names
    )


def test_a_change_with_everything_in_place_is_let_through() -> None:
    assert decide(facts()) == []


def test_checks_refuse_a_head_with_no_record() -> None:
    refused = decide(facts(checks=None))

    assert [refusal.rule for refusal in refused] == ["checks"]
    assert "devgates.checks" in refused[0].do


def test_checks_refuse_a_record_with_a_failed_command() -> None:
    assert rules_refused(facts(checks=checks(0, 1, 0))) == {"checks"}


def test_checks_refuse_a_record_of_another_commit() -> None:
    assert rules_refused(facts(checks=checks(0, 0, commit="b" * 40))) == {"checks"}


def test_checks_refuse_a_record_with_no_commands() -> None:
    assert rules_refused(facts(checks=checks())) == {"checks"}


def test_checks_refuse_a_record_of_one_command_that_passed() -> None:
    assert rules_refused(facts(checks=checks(0))) == {"checks"}


def test_checks_refuse_a_record_with_a_command_missing() -> None:
    assert rules_refused(facts(checks=checks(0, 0, 0, 0))) == {"checks"}


def test_checks_refuse_a_record_with_a_command_twice() -> None:
    record = checks(0, 0, 0, 0, 0)
    twice = replace(record, results=(*record.results[:4], record.results[3]))

    assert rules_refused(facts(checks=twice)) == {"checks"}


def test_checks_refuse_a_record_with_a_command_that_is_not_one_of_the_five() -> None:
    record = checks(0, 0, 0, 0, 0)
    other = replace(record.results[4], command="true")

    assert rules_refused(facts(checks=replace(record, results=(*record.results[:4], other)))) == {
        "checks"
    }


def test_checks_name_the_commands_that_are_missing() -> None:
    refusals = decide(facts(checks=checks(0, 0, 0)))

    assert [refusal.rule for refusal in refusals] == ["checks"]
    assert command_text(3) in refusals[0].reason
    assert command_text(4) in refusals[0].reason


def test_a_flow_change_of_146_lines_needs_a_review() -> None:
    assert rules_refused(facts(files=flow_change())) == {"review_present"}


def test_99_lines_of_code_need_no_review() -> None:
    assert rules_refused(facts(files=(ChangedFile("src/muninn/core/a.py", 90, 9),))) == set()


def test_100_lines_of_code_need_a_review() -> None:
    subject = facts(files=(ChangedFile("src/muninn/core/a.py", 60, 40),))

    assert rules_refused(subject) == {"review_present"}


def test_lines_are_added_across_files_outside_documents() -> None:
    subject = facts(
        files=(ChangedFile("src/muninn/core/a.py", 50, 0), ChangedFile("tests/test_a.py", 50, 0))
    )

    assert rules_refused(subject) == {"review_present"}


def test_500_lines_under_docs_need_no_review() -> None:
    assert rules_refused(facts(files=(ChangedFile("docs/decisions/0099-x.md", 500, 0),))) == set()


def test_500_lines_of_markdown_and_rules_need_no_review() -> None:
    subject = facts(
        files=(ChangedFile("README.md", 200, 0), ChangedFile(".claude/rules/writing.md", 300, 0))
    )

    assert rules_refused(subject) == set()


def test_120_lines_of_a_skill_under_src_need_a_review() -> None:
    subject = facts(files=(ChangedFile("src/muninn/skills/x/SKILL.md", 120, 0),))

    assert "review_present" in rules_refused(subject)


def test_one_line_in_the_hooks_needs_a_review() -> None:
    subject = facts(files=(ChangedFile(".claude/hooks/block.py", 1, 0),))

    assert rules_refused(subject) == {"review_present"}


def test_one_line_in_the_settings_needs_a_review() -> None:
    assert rules_refused(facts(files=(ChangedFile(".claude/settings.json", 1, 0),))) == {
        "review_present"
    }


def test_one_line_in_devgates_needs_a_review() -> None:
    assert rules_refused(facts(files=(ChangedFile("devgates/merge.py", 1, 0),))) == {
        "review_present"
    }


def test_a_review_present_lets_a_flow_change_through() -> None:
    assert decide(facts(files=flow_change(), reviews=(review(1),))) == []


def test_review_refuses_a_second_time_when_the_diff_changed_after_the_only_review() -> None:
    subject = facts(files=flow_change(), reviews=(review(1),), head_patch_id="p2")

    refused = decide(subject)

    assert [refusal.rule for refusal in refused] == ["review_again"]
    assert "devgates.review" in refused[0].do


def test_two_reviews_need_nothing_more_whatever_the_diff_became() -> None:
    subject = facts(
        files=flow_change(),
        reviews=(review(1), review(2, patch_id="p2")),
        head_patch_id="p3",
    )

    assert decide(subject) == []


def test_a_failed_second_try_does_not_count_as_the_second_review() -> None:
    subject = facts(
        files=flow_change(),
        reviews=(review(1), review(2, outcome="failed", reason="login failed")),
        head_patch_id="p2",
    )

    assert rules_refused(subject) == {"review_again"}


def test_a_review_needed_no_longer_asks_for_a_second_one_when_the_diff_is_the_same() -> None:
    assert decide(facts(files=flow_change(), reviews=(review(1),), head_patch_id="p1")) == []


def test_a_usage_limit_record_stands_in_and_the_notice_names_the_reason() -> None:
    subject = facts(
        files=flow_change(),
        reviews=(review(1, outcome="usage_limit", reason="You've hit your usage limit"),),
    )

    assert decide(subject) == []
    assert notices(subject) == ["Codex 리뷰 생략: You've hit your usage limit"]


def test_a_usage_limit_after_one_review_stands_in_for_the_second() -> None:
    subject = facts(
        files=flow_change(),
        reviews=(review(1), review(2, outcome="usage_limit", reason="usage limit")),
        head_patch_id="p2",
    )

    assert decide(subject) == []
    assert notices(subject) == ["Codex 리뷰 생략: usage limit"]


def test_a_usage_limit_before_the_review_that_ran_does_not_stand_in_for_a_second() -> None:
    subject = facts(
        files=flow_change(),
        reviews=(review(1, outcome="usage_limit", reason="usage limit"), review(2)),
        head_patch_id="p2",
    )

    assert rules_refused(subject) == {"review_again"}
    assert notices(subject) == []


def test_a_failure_after_a_usage_limit_cancels_the_stand_in() -> None:
    subject = facts(
        files=flow_change(),
        reviews=(
            review(1, outcome="usage_limit", reason="usage limit"),
            review(2, outcome="failed", reason="model refused"),
        ),
    )

    assert rules_refused(subject) == {"review_failed"}


def test_no_notice_when_no_review_was_needed() -> None:
    subject = facts(reviews=(review(1, outcome="usage_limit", reason="usage limit"),))

    assert notices(subject) == []


def test_a_failed_review_and_no_other_is_refused_and_says_to_fix_the_setup() -> None:
    subject = facts(
        files=flow_change(),
        reviews=(review(1, outcome="failed", reason="The 'gpt-6.2-sol' model is not supported"),),
    )

    refused = decide(subject)

    assert [refusal.rule for refusal in refused] == ["review_failed"]
    assert "gpt-6.2-sol" in refused[0].reason
    assert "devgates.review" in refused[0].do
    assert notices(subject) == []


def test_a_failed_record_does_not_hide_a_review_that_ran() -> None:
    subject = facts(
        files=flow_change(),
        reviews=(review(1, outcome="failed", reason="login"), review(2)),
    )

    assert decide(subject) == []


def test_a_fix_with_no_commit_of_only_tests_is_refused() -> None:
    refused = decide(facts(title="fix(core): stop the crash"))

    assert [refusal.rule for refusal in refused] == ["failing_test"]


@pytest.mark.parametrize(
    "title", ["fix: stop it", "fix(core): stop it", "fix!: stop it", "fix(core)!: stop it"]
)
def test_a_title_of_the_type_fix_is_a_fix(title: str) -> None:
    assert [refusal.rule for refusal in decide(facts(title=title))] == ["failing_test"]


@pytest.mark.parametrize(
    "title",
    ["fixture cleanup", "fixes the thing", "feat: fix the thing", "docs(fix): note", "prefix: x"],
)
def test_a_title_that_does_not_have_the_type_fix_is_not_a_fix(title: str) -> None:
    assert decide(facts(title=title)) == []


def test_a_fix_whose_test_commit_passes_at_that_commit_is_refused() -> None:
    subject = facts(
        title="fix(core): stop the crash",
        only_tests_commits=(OnlyTestsCommit("c" * 40, ("tests/test_a.py",), fails=False),),
    )

    refused = decide(subject)

    assert [refusal.rule for refusal in refused] == ["failing_test"]
    assert "c" * 12 in refused[0].reason


def test_a_fix_whose_tests_could_not_be_run_is_refused_with_the_reason() -> None:
    commit = OnlyTestsCommit(
        "c" * 40, ("tests/test_a.py",), fails=False, could_not_run="no cache folder"
    )

    refused = decide(facts(title="fix: x", only_tests_commits=(commit,)))

    assert [refusal.rule for refusal in refused] == ["failing_test"]
    assert "could not be run" in refused[0].reason
    assert "no cache folder" in refused[0].reason


def test_a_fix_whose_test_commit_fails_is_let_through() -> None:
    subject = facts(
        title="fix(core): stop the crash",
        only_tests_commits=(OnlyTestsCommit("c" * 40, ("tests/test_a.py",), fails=True),),
    )

    assert decide(subject) == []


def test_one_failing_commit_among_passing_ones_is_enough() -> None:
    subject = facts(
        title="fix: x",
        only_tests_commits=(
            OnlyTestsCommit("c" * 40, ("tests/test_a.py",), fails=False),
            OnlyTestsCommit("d" * 40, ("tests/test_b.py",), fails=True),
        ),
    )

    assert decide(subject) == []


def test_a_title_that_is_not_a_fix_needs_no_failing_test() -> None:
    assert decide(facts(title="feat: add")) == []
    assert decide(facts(title="refactor: move")) == []


def test_several_refusals_are_all_reported() -> None:
    subject = facts(title="fix: x", checks=None, files=flow_change())

    assert rules_refused(subject) == {"checks", "review_present", "failing_test"}
