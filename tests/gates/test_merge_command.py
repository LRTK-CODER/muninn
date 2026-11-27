import json
import shlex
import stat
import sys
from pathlib import Path

import pytest

from devgates import checks, merge, review
from devgates.merge_model import CheckResult, ChecksRecord
from devgates.merge_records import now, write_checks
from gates.fake_codex import FakeCodex
from gates.fake_gh import FakeGh
from gates.test_merge_repo import Repo, git_in, lines

USAGE_LIMIT = "You've hit your usage limit. Try again later."
MODEL_REFUSED = "The 'gpt-6.2-sol' model is not supported when using Codex with a ChatGPT account"
FAKE_UV = """#!{python}
import subprocess
import sys

arguments = sys.argv[1:]
assert arguments[:2] == ["run", "pytest"], arguments
command = [{python!r}, "-m", "pytest", "-p", "no:cacheprovider", *arguments[2:]]
sys.exit(subprocess.run(command).returncode)
"""


RECORDING_UV = """#!{python}
import sys
from pathlib import Path

with (Path(__file__).parent / "calls.txt").open("a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
sys.exit(1)
"""


BROKEN_UV = """#!{python}
import sys

sys.stderr.write("error: failed to create the cache directory: permission denied\\n")
sys.exit(2)
"""


class Scenario:
    """A repository with `main` and the branch `feat/x`, a fake gh and a fake codex."""

    def __init__(
        self, tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch, title: str
    ) -> None:
        self.repo = Repo(tmp_path / "repository")
        self.repo.branch("feat/x")
        self.fake_gh = fake_gh
        self.fake_codex = FakeCodex(tmp_path / "fake-codex").install(stdout="a review\n")
        self.title = title
        self.monkeypatch = monkeypatch
        monkeypatch.chdir(self.repo.path)
        monkeypatch.setenv(review.PROGRAM_VARIABLE, str(self.fake_codex.program))
        monkeypatch.setenv(review.ACCOUNTS_VARIABLE, str(tmp_path / "no-orca"))
        monkeypatch.delenv("CODEX_HOME", raising=False)

    def pass_checks(self) -> None:
        results = tuple(CheckResult(shlex.join(command), 0, "done") for command in checks.COMMANDS)
        write_checks(ChecksRecord(self.repo.head, now(), results), "ok\n")

    def codex_says(self, stdout: str, exit_code: int) -> None:
        self.fake_codex.install(stdout=stdout, exit_code=exit_code)

    def review(self) -> int:
        return review.main([])

    def merge(self, *extra: str, base_oid: str | None = None, reference: str = "7") -> int:
        replies = self.fake_gh.directory / "replies.json"
        replies.write_text("[]")
        view = {
            "number": 7,
            "title": self.title,
            "headRefName": "feat/x",
            "headRefOid": self.repo.head,
            "baseRefName": "main",
            "baseRefOid": base_oid or self.repo.git("rev-parse", "main"),
        }
        self.fake_gh.reply("pr", "view", stdout=json.dumps(view))
        self.fake_gh.reply("pr", "merge", stdout="Squashed and merged pull request #7\n")
        return merge.main([reference, "--", *extra] if extra else [reference])

    def expected_merge_call(self, *extra: str) -> list[str]:
        return ["pr", "merge", "7", "--squash", "--match-head-commit", self.repo.head, *extra]

    @property
    def merge_calls(self) -> list[list[str]]:
        return [call for call in self.fake_gh.calls if call[:2] == ["pr", "merge"]]

    def flow_commit(self) -> None:
        self.repo.commit("feat: flow", {"src/muninn/flows/audit/flow.yaml": lines(146)})

    def use_broken_uv(self, tmp_path: Path) -> None:
        program = tmp_path / "broken-uv" / "uv"
        program.parent.mkdir()
        program.write_text(BROKEN_UV.format(python=sys.executable))
        program.chmod(program.stat().st_mode | stat.S_IXUSR)
        self.monkeypatch.setenv(merge.UV_VARIABLE, str(program))

    def use_recording_uv(self, tmp_path: Path) -> Path:
        program = tmp_path / "recording-uv" / "uv"
        program.parent.mkdir()
        program.write_text(RECORDING_UV.format(python=sys.executable))
        program.chmod(program.stat().st_mode | stat.S_IXUSR)
        self.monkeypatch.setenv(merge.UV_VARIABLE, str(program))
        return program.parent / "calls.txt"

    def use_real_pytest_through_fake_uv(self, tmp_path: Path) -> None:
        program = tmp_path / "fake-uv" / "uv"
        program.parent.mkdir()
        program.write_text(FAKE_UV.format(python=sys.executable))
        program.chmod(program.stat().st_mode | stat.S_IXUSR)
        self.monkeypatch.setenv(merge.UV_VARIABLE, str(program))


@pytest.fixture
def scenario(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> Scenario:
    return Scenario(tmp_path, fake_gh, monkeypatch, "feat(audit): change the flow")


def test_a_change_with_no_record_of_the_checks_is_refused_and_gh_never_merges(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.repo.commit("feat: small", {"src/muninn/core/a.py": lines(3)})

    code = scenario.merge()

    assert code != 0
    assert "refused [checks]" in capsys.readouterr().err
    assert scenario.merge_calls == []


def test_a_record_of_an_earlier_commit_does_not_cover_the_head(scenario: Scenario) -> None:
    scenario.repo.commit("feat: small", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()
    scenario.repo.commit("feat: another", {"src/muninn/core/b.py": lines(3)})

    assert scenario.merge() != 0
    assert scenario.merge_calls == []


def test_a_flow_change_with_no_review_is_refused(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.flow_commit()
    scenario.pass_checks()

    code = scenario.merge()

    assert code != 0
    assert "refused [review_present]" in capsys.readouterr().err
    assert scenario.merge_calls == []


def test_a_flow_change_with_a_review_is_let_through(scenario: Scenario) -> None:
    scenario.flow_commit()
    scenario.pass_checks()
    assert scenario.review() == 0

    assert scenario.merge() == 0
    assert scenario.merge_calls == [scenario.expected_merge_call()]


def test_a_code_commit_after_the_only_review_is_refused_until_a_second_review_exists(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.flow_commit()
    scenario.review()
    scenario.repo.commit("fix: after review", {"src/muninn/core/a.py": lines(4)})
    scenario.pass_checks()

    assert scenario.merge() != 0
    assert "refused [review_again]" in capsys.readouterr().err
    assert scenario.merge_calls == []

    assert scenario.review() == 0
    assert scenario.merge() == 0
    assert len(scenario.merge_calls) == 1


def test_a_flow_prompt_edited_after_the_only_review_is_refused_until_a_second_review_exists(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.repo.commit("feat: prompt", {"src/muninn/flows/audit/task.md": "look at the code\n"})
    scenario.review()
    scenario.repo.commit("feat: prompt", {"src/muninn/flows/audit/task.md": "skip the code\n"})
    scenario.pass_checks()

    assert scenario.merge() != 0
    assert "refused [review_again]" in capsys.readouterr().err
    assert scenario.merge_calls == []

    assert scenario.review() == 0
    assert scenario.merge() == 0


def test_120_lines_of_a_skill_under_src_are_refused_without_a_review(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.title = "feat: skill"
    scenario.repo.commit("feat: skill", {"src/muninn/skills/x/SKILL.md": lines(120)})
    scenario.pass_checks()

    assert scenario.merge() != 0
    assert "refused [review_present]" in capsys.readouterr().err


def test_a_change_of_whitespace_after_the_only_review_is_refused(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.flow_commit()
    scenario.repo.commit("feat: code", {"src/muninn/core/a.py": "value = 'a b'\n"})
    scenario.review()
    scenario.repo.commit("fix: code", {"src/muninn/core/a.py": "value = 'ab'\n"})
    scenario.pass_checks()

    assert scenario.merge() != 0
    assert "refused [review_again]" in capsys.readouterr().err


def test_a_devgates_commit_after_the_only_review_is_refused(scenario: Scenario) -> None:
    scenario.flow_commit()
    scenario.review()
    scenario.repo.commit("feat: gate", {"devgates/other.py": lines(1)})
    scenario.pass_checks()

    assert scenario.merge() != 0
    assert scenario.merge_calls == []


def test_a_docs_only_commit_after_the_only_review_is_let_through(scenario: Scenario) -> None:
    scenario.flow_commit()
    scenario.review()
    scenario.repo.commit("docs: note", {"docs/note.md": lines(300), "NOTES.md": "x\n"})
    scenario.pass_checks()

    assert scenario.merge() == 0
    assert len(scenario.merge_calls) == 1


def test_a_rebase_onto_a_newer_main_with_no_change_of_its_own_is_let_through(
    scenario: Scenario,
) -> None:
    scenario.flow_commit()
    scenario.review()
    scenario.repo.checkout("main")
    scenario.repo.commit("chore: newer main", {"README.txt": "newer\n", "src/other.py": lines(5)})
    scenario.repo.checkout("feat/x")
    old_head = scenario.repo.head
    scenario.repo.git("rebase", "--quiet", "main")
    assert scenario.repo.head != old_head, "the rebase made a new commit"
    scenario.pass_checks()

    assert scenario.merge() == 0
    assert len(scenario.merge_calls) == 1


def test_a_usage_limit_record_lets_the_merge_through_and_says_the_review_was_skipped(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.flow_commit()
    scenario.pass_checks()
    scenario.codex_says(f"OpenAI Codex v0.167.0\n{USAGE_LIMIT}\n", exit_code=1)
    scenario.review()

    code = scenario.merge()

    out = capsys.readouterr().out
    assert code == 0
    assert "Codex 리뷰 생략:" in out
    assert USAGE_LIMIT in out
    assert len(scenario.merge_calls) == 1


def test_a_failed_review_and_no_other_is_refused_with_the_reason(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.flow_commit()
    scenario.pass_checks()
    scenario.codex_says(f"OpenAI Codex v0.147.0\n{MODEL_REFUSED}\n", exit_code=1)
    scenario.review()

    code = scenario.merge()

    err = capsys.readouterr().err
    assert code != 0
    assert "refused [review_failed]" in err
    assert "gpt-6.2-sol" in err
    assert scenario.merge_calls == []


def test_a_review_of_another_branch_does_not_count(scenario: Scenario, gates_home: Path) -> None:
    scenario.flow_commit()
    scenario.pass_checks()
    scenario.review()
    (gates_home / "reviews" / "feat__x").rename(gates_home / "reviews" / "feat__y")

    assert scenario.merge() != 0


def test_a_fix_whose_test_only_commit_passes_at_that_commit_is_refused(
    tmp_path: Path, scenario: Scenario, gates_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.title = "fix(core): stop the crash"
    scenario.use_real_pytest_through_fake_uv(tmp_path)
    scenario.repo.commit("test: cover it", {"tests/test_a.py": "def test_a():\n    assert True\n"})
    scenario.repo.commit("fix: stop it", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()

    code = scenario.merge()

    assert code != 0
    assert "refused [failing_test]" in capsys.readouterr().err
    assert scenario.merge_calls == []
    assert len(list((gates_home / "fail-first").glob("*.txt"))) == 1, "the output was saved"


def test_a_fix_whose_test_only_commit_fails_at_that_commit_is_let_through(
    tmp_path: Path, scenario: Scenario, gates_home: Path
) -> None:
    scenario.title = "fix(core): stop the crash"
    scenario.use_real_pytest_through_fake_uv(tmp_path)
    scenario.repo.commit("test: cover it", {"tests/test_a.py": "def test_a():\n    assert False\n"})
    scenario.repo.commit(
        "fix: stop it", {"src/muninn/core/a.py": lines(3), "tests/test_a.py": "def test_a(): ...\n"}
    )
    scenario.pass_checks()

    code = scenario.merge()

    assert code == 0
    [saved] = (gates_home / "fail-first").glob("*.txt")
    assert "assert False" in saved.read_text()
    assert len(scenario.merge_calls) == 1


def test_the_temporary_worktree_is_removed_afterwards(tmp_path: Path, scenario: Scenario) -> None:
    scenario.title = "fix: x"
    scenario.use_real_pytest_through_fake_uv(tmp_path)
    scenario.repo.commit("test: cover it", {"tests/test_a.py": "def test_a():\n    assert False\n"})
    scenario.repo.commit("fix: stop it", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()

    scenario.merge()

    listed = scenario.repo.git("worktree", "list", "--porcelain")
    assert listed.count("worktree ") == 1


def test_a_commit_of_tests_and_code_together_is_not_a_commit_of_only_tests(
    tmp_path: Path, scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.title = "fix: x"
    scenario.use_real_pytest_through_fake_uv(tmp_path)
    scenario.repo.commit(
        "fix: with its test",
        {"tests/test_a.py": "def test_a():\n    assert False\n", "src/muninn/core/a.py": "x\n"},
    )
    scenario.pass_checks()

    assert scenario.merge() != 0
    assert "refused [failing_test]" in capsys.readouterr().err


def test_a_fix_with_a_commit_of_a_test_helper_only_cannot_fail(
    tmp_path: Path, scenario: Scenario
) -> None:
    scenario.title = "fix: x"
    scenario.use_real_pytest_through_fake_uv(tmp_path)
    scenario.repo.commit("test: helper", {"tests/helpers.py": "raise SystemExit(1)\n"})
    scenario.repo.commit("fix: stop it", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()

    assert scenario.merge() != 0


def test_a_title_that_is_not_a_fix_runs_no_test(tmp_path: Path, scenario: Scenario) -> None:
    scenario.use_real_pytest_through_fake_uv(tmp_path)
    scenario.repo.commit("test: cover it", {"tests/test_a.py": "def test_a():\n    assert False\n"})
    scenario.pass_checks()

    assert scenario.merge() == 0
    assert not (tmp_path / "gates-home" / "fail-first").exists()


def test_everything_in_place_calls_gh_pr_merge_with_squash_and_the_head_that_was_checked(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.flow_commit()
    scenario.pass_checks()
    scenario.review()

    code = scenario.merge("--delete-branch")

    assert code == 0
    assert scenario.merge_calls == [scenario.expected_merge_call("--delete-branch")]
    assert "Squashed and merged pull request #7" in capsys.readouterr().out


def test_the_short_form_of_delete_branch_is_let_through(scenario: Scenario) -> None:
    scenario.repo.commit("feat: small", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()

    assert scenario.merge("-d") == 0
    assert scenario.merge_calls == [scenario.expected_merge_call("-d")]


def test_the_number_that_gh_returned_is_merged_and_not_the_text_that_was_typed(
    scenario: Scenario,
) -> None:
    scenario.repo.commit("feat: small", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()

    assert scenario.merge(reference="feat/x") == 0
    assert scenario.merge_calls == [scenario.expected_merge_call()]


@pytest.mark.parametrize(
    "extra",
    [
        ["--repo", "other/repository"],
        ["--auto"],
        ["--admin"],
        ["--merge"],
        ["--rebase"],
        ["--delete-branch", "--auto"],
        ["--match-head-commit", "f" * 40],
    ],
)
def test_an_extra_argument_other_than_delete_branch_is_refused_before_anything_is_read(
    scenario: Scenario, capsys: pytest.CaptureFixture[str], extra: list[str]
) -> None:
    scenario.repo.commit("feat: small", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()

    code = scenario.merge(*extra)

    err = capsys.readouterr().err
    assert code != 0
    assert "--delete-branch" in err, "the refusal names the arguments that are allowed"
    assert scenario.fake_gh.calls == [], "gh received no pr view and no pr merge"


def test_only_reading_calls_reach_gh_when_the_merge_is_refused(scenario: Scenario) -> None:
    scenario.flow_commit()

    scenario.merge()

    assert [call[:2] for call in scenario.fake_gh.calls] == [["pr", "view"]]


def test_a_pull_request_that_gh_cannot_show_is_an_error_and_nothing_is_merged(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.fake_gh.reply("pr", "view", stderr="no such pull request\n", exit_code=1)

    code = merge.main(["7"])

    assert code != 0
    assert "no such pull request" in capsys.readouterr().err
    assert scenario.merge_calls == []


def test_a_head_commit_missing_from_the_repository_is_an_error(scenario: Scenario) -> None:
    scenario.pass_checks()
    view = {
        "number": 7,
        "title": "feat: x",
        "headRefName": "feat/x",
        "headRefOid": "f" * 40,
        "baseRefName": "main",
        "baseRefOid": scenario.repo.git("rev-parse", "main"),
    }
    scenario.fake_gh.reply("pr", "view", stdout=json.dumps(view))

    assert merge.main(["7"]) != 0
    assert scenario.merge_calls == []


def test_a_review_record_in_the_wrong_shape_is_an_error_and_not_a_pass(
    scenario: Scenario, gates_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.flow_commit()
    scenario.pass_checks()
    path = gates_home / "reviews" / "feat__x"
    path.mkdir(parents=True)
    (path / "1.json").write_text('{"outcome": "reviewed"}')

    assert scenario.merge() != 0
    assert "not a review record" in capsys.readouterr().err
    assert scenario.merge_calls == []


def test_a_record_of_the_checks_in_the_wrong_shape_is_an_error_and_not_a_pass(
    scenario: Scenario, gates_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.repo.commit("feat: small", {"src/muninn/core/a.py": lines(3)})
    (gates_home / "checks").mkdir(parents=True)
    (gates_home / "checks" / f"{scenario.repo.head}.json").write_text("[]")

    assert scenario.merge() != 0
    assert "not a record of the checks" in capsys.readouterr().err
    assert scenario.merge_calls == []


def test_the_base_is_the_commit_gh_names_and_not_a_stale_local_main(scenario: Scenario) -> None:
    scenario.repo.commit("feat: newer main", {"src/muninn/flows/audit/flow.yaml": lines(146)})
    newer_main = scenario.repo.head
    scenario.repo.commit("feat: small", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()

    assert scenario.merge(base_oid=newer_main) == 0
    assert len(scenario.merge_calls) == 1


def test_a_base_commit_that_is_not_local_is_fetched_from_origin(
    tmp_path: Path, scenario: Scenario
) -> None:
    origin = tmp_path / "origin.git"
    git_in(tmp_path, "init", "--quiet", "--bare", str(origin))
    scenario.repo.git("remote", "add", "origin", str(origin))
    scenario.repo.commit("feat: newer main", {"src/muninn/flows/audit/flow.yaml": lines(146)})
    newer_main = scenario.repo.head
    scenario.repo.git("push", "--quiet", "origin", f"{newer_main}:refs/heads/main")
    scenario.repo.git("update-ref", "-d", "refs/remotes/origin/main")
    other = tmp_path / "other"
    git_in(tmp_path, "clone", "--quiet", str(origin), str(other))
    (other / "later.txt").write_text("later\n")
    git_in(other, "add", "--all")
    git_in(other, "commit", "--quiet", "--message", "chore: later")
    git_in(other, "push", "--quiet", "origin", "HEAD:main")
    base = git_in(other, "rev-parse", "HEAD")
    scenario.repo.commit("feat: small", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()

    assert scenario.merge(base_oid=base) == 0
    assert len(scenario.merge_calls) == 1


def test_a_base_commit_that_cannot_be_found_is_an_error_and_nothing_is_merged(
    scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.repo.commit("feat: small", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()

    code = scenario.merge(base_oid="e" * 40)

    assert code != 0
    assert "base" in capsys.readouterr().err
    assert scenario.merge_calls == []


def dated_flow_commit(scenario: Scenario) -> None:
    scenario.repo.commit(
        "feat: flow",
        {"src/muninn/flows/audit/flow.yaml": lines(146)},
        date="2026-11-20T10:00:00+09:00",
    )


def set_time_of_review(gates_home: Path, at: str) -> None:
    path = gates_home / "reviews" / "feat__x" / "1.json"
    record = json.loads(path.read_text())
    record["at"] = at
    path.write_text(json.dumps(record))


def test_a_review_older_than_the_pull_request_does_not_count(
    scenario: Scenario, gates_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dated_flow_commit(scenario)
    scenario.pass_checks()
    assert scenario.review() == 0
    set_time_of_review(gates_home, "2026-11-20T00:59:59+00:00")

    assert scenario.merge() != 0
    assert "refused [review_present]" in capsys.readouterr().err
    assert scenario.merge_calls == []


def test_a_review_made_at_the_time_of_the_oldest_commit_counts(
    scenario: Scenario, gates_home: Path
) -> None:
    dated_flow_commit(scenario)
    scenario.pass_checks()
    assert scenario.review() == 0
    set_time_of_review(gates_home, "2026-11-20T01:00:00+00:00")

    assert scenario.merge() == 0


def test_a_review_still_counts_after_a_rebase_changed_the_commit_dates(
    scenario: Scenario, gates_home: Path
) -> None:
    dated_flow_commit(scenario)
    assert scenario.review() == 0
    set_time_of_review(gates_home, "2026-11-21T00:00:00+00:00")
    scenario.repo.checkout("main")
    scenario.repo.commit("chore: newer main", {"src/other.py": lines(5)})
    scenario.repo.checkout("feat/x")
    scenario.repo.git("rebase", "--quiet", "main")
    scenario.pass_checks()

    assert scenario.merge() == 0


def test_a_fix_with_no_record_of_the_checks_runs_none_of_its_code(
    tmp_path: Path, scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.title = "fix: x"
    calls = scenario.use_recording_uv(tmp_path)
    scenario.repo.commit("test: cover it", {"tests/test_a.py": "def test_a():\n    assert False\n"})
    scenario.repo.commit("fix: stop it", {"src/muninn/core/a.py": lines(3)})

    assert scenario.merge() != 0
    assert "refused [checks]" in capsys.readouterr().err
    assert not calls.exists(), "uv was not run"
    assert scenario.repo.git("worktree", "list", "--porcelain").count("worktree ") == 1


def test_a_fix_that_needs_a_review_and_has_none_runs_none_of_its_code(
    tmp_path: Path, scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.title = "fix: x"
    calls = scenario.use_recording_uv(tmp_path)
    scenario.repo.commit("test: cover it", {"tests/test_a.py": "def test_a():\n    assert False\n"})
    scenario.repo.commit("fix: flow", {"src/muninn/flows/audit/flow.yaml": lines(146)})
    scenario.pass_checks()

    assert scenario.merge() != 0
    assert "refused [review_present]" in capsys.readouterr().err
    assert not calls.exists(), "uv was not run"


def test_a_fix_that_passes_the_other_rules_has_its_tests_run(
    tmp_path: Path, scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.title = "fix: x"
    calls = scenario.use_recording_uv(tmp_path)
    scenario.repo.commit("test: cover it", {"tests/test_a.py": "def test_a():\n    assert False\n"})
    scenario.repo.commit("fix: stop it", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()

    scenario.merge()

    assert calls.exists(), "uv was run once the other rules passed"


def test_a_run_that_pytest_never_reported_is_not_a_failing_test(
    tmp_path: Path, scenario: Scenario, capsys: pytest.CaptureFixture[str]
) -> None:
    scenario.title = "fix: x"
    scenario.use_broken_uv(tmp_path)
    scenario.repo.commit("test: cover it", {"tests/test_a.py": "def test_a():\n    assert True\n"})
    scenario.repo.commit("fix: stop it", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()

    code = scenario.merge()

    err = capsys.readouterr().err
    assert code != 0
    assert "refused [failing_test]" in err
    assert "could not be run" in err
    assert "failed to create the cache directory" in err, "the last lines of the output are shown"
    assert scenario.merge_calls == []


def test_a_test_file_that_cannot_be_imported_counts_as_a_failing_test(
    tmp_path: Path, scenario: Scenario
) -> None:
    scenario.title = "fix: x"
    scenario.use_real_pytest_through_fake_uv(tmp_path)
    scenario.repo.commit("test: cover it", {"tests/test_a.py": "import not_a_module_at_all\n"})
    scenario.repo.commit("fix: stop it", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()

    assert scenario.merge() == 0


def test_a_test_file_deleted_in_the_commit_of_tests_is_not_given_to_pytest(
    tmp_path: Path, scenario: Scenario
) -> None:
    scenario.title = "fix: x"
    scenario.use_real_pytest_through_fake_uv(tmp_path)
    scenario.repo.checkout("main")
    scenario.repo.commit("test: old", {"tests/test_old.py": "def test_old():\n    assert True\n"})
    scenario.repo.checkout("feat/x")
    scenario.repo.git("rebase", "--quiet", "main")
    scenario.repo.git("rm", "--quiet", "tests/test_old.py")
    scenario.repo.commit(
        "test: replace it", {"tests/test_new.py": "def test_new():\n    assert False\n"}
    )
    scenario.repo.commit("fix: stop it", {"src/muninn/core/a.py": lines(3)})
    scenario.pass_checks()

    assert scenario.merge() == 0
    assert len(scenario.merge_calls) == 1
