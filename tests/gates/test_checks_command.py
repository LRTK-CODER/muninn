import json
import sys
from pathlib import Path

import pytest

from devgates import checks
from devgates.merge_records import read_checks
from gates.test_merge_repo import Repo


def small_commands(*exit_codes: int) -> tuple[tuple[str, ...], ...]:
    return tuple(
        (sys.executable, "-c", f"import sys; print('output of {n}'); sys.exit({code})")
        for n, code in enumerate(exit_codes)
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    made = Repo(tmp_path / "repository")
    monkeypatch.chdir(made.path)
    return made


def test_a_record_of_the_head_commit_is_written_and_the_run_exits_zero(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(checks, "COMMANDS", small_commands(0, 0, 0, 0, 0))

    code = checks.main()

    record = read_checks(repo.head)
    assert code == 0
    assert record is not None, "a record named after HEAD exists"
    assert record.commit == repo.head
    assert [result.exit_code for result in record.results] == [0, 0, 0, 0, 0]
    assert [result.last_line for result in record.results][2] == "output of 2"
    printed = capsys.readouterr().out.splitlines()
    assert sum(line.startswith("passed:") for line in printed) == 5


def test_the_full_output_is_saved_beside_the_record(
    repo: Repo, gates_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checks, "COMMANDS", small_commands(0, 0))

    checks.main()

    saved = (gates_home / "checks" / f"{repo.head}.log").read_text()
    assert "output of 0" in saved
    assert "output of 1" in saved


def test_a_dirty_worktree_is_refused_and_no_record_is_written(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(checks, "COMMANDS", small_commands(0))
    (repo.path / "README.txt").write_text("changed\n")

    code = checks.main()

    assert code != 0
    assert "uncommitted" in capsys.readouterr().err
    assert read_checks(repo.head) is None


def test_an_untracked_file_also_makes_the_worktree_dirty(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checks, "COMMANDS", small_commands(0))
    (repo.path / "new.txt").write_text("new\n")

    assert checks.main() != 0
    assert read_checks(repo.head) is None


def test_one_failing_command_exits_nonzero_and_the_record_says_which(
    repo: Repo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(checks, "COMMANDS", small_commands(0, 3, 0))

    code = checks.main()

    record = read_checks(repo.head)
    assert code != 0
    assert record is not None
    assert [result.exit_code for result in record.results] == [0, 3, 0]
    assert "FAILED (exit 3)" in capsys.readouterr().out


def test_a_program_that_cannot_start_counts_as_a_failure(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checks, "COMMANDS", (("/no/such/program",),))

    code = checks.main()

    record = read_checks(repo.head)
    assert code != 0
    assert record is not None
    assert record.results[0].exit_code == 127


def test_the_record_is_plain_json_with_the_commit_the_time_and_each_command(
    repo: Repo, gates_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(checks, "COMMANDS", small_commands(0))

    checks.main()

    raw = json.loads((gates_home / "checks" / f"{repo.head}.json").read_text())
    assert set(raw) == {"commit", "at", "results"}
    assert set(raw["results"][0]) == {"command", "exit_code", "last_line"}


def test_the_five_commands_of_the_project_are_the_default() -> None:
    assert [command[2:] for command in checks.COMMANDS] == [
        ("ruff", "check"),
        ("ruff", "format", "--check"),
        ("mypy", "--strict"),
        ("lint-imports",),
        ("pytest",),
    ]
