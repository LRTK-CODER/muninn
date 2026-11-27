import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
HOOK = REPOSITORY / ".claude" / "hooks" / "block_benchmark_data.py"
BLOCKED = 2


def hook_environment(*, allow: bool = False) -> dict[str, str]:
    environment = {**os.environ, "CLAUDE_PROJECT_DIR": str(REPOSITORY)}
    environment.pop("MUNINN_BENCHMARK_DATA", None)
    if allow:
        environment["MUNINN_BENCHMARK_DATA"] = "allow"
    return environment


def run_hook(
    tool: str, arguments: dict[str, Any], *, allow: bool = False, cwd: Path = REPOSITORY
) -> subprocess.CompletedProcess[str]:
    call = {"tool_name": tool, "tool_input": arguments, "cwd": str(cwd)}
    return subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK)],
        input=json.dumps(call),
        env=hook_environment(allow=allow),
        capture_output=True,
        text=True,
        check=False,
    )


def bash(command: str, **options: Any) -> subprocess.CompletedProcess[str]:
    return run_hook("Bash", {"command": command}, **options)


@pytest.mark.parametrize(
    "file_path",
    [
        "benchmarks/dev/answers/vampi.json",
        "./benchmarks/holdout/answers/x.json",
        str(REPOSITORY / "benchmarks" / "dev" / "PROVENANCE.json"),
        "benchmarks/scoring/../dev/answers/vampi.json",
        "/elsewhere/worktrees/other/benchmarks/dev/answers/vampi.json",
        "benchmarks/answers.json",
    ],
)
def test_reading_the_answers_is_blocked(file_path: str) -> None:
    result = run_hook("Read", {"file_path": file_path})

    assert result.returncode == BLOCKED
    assert "benchmarks/dev and benchmarks/holdout" in result.stderr


@pytest.mark.parametrize(
    "file_path",
    [
        "benchmarks/scoring/score.py",
        "benchmarks/__init__.py",
        "tests/data/benchmark/dev/answers/fakeshop.json",
        "tests/data/benchmark/FORMAT.md",
        "src/muninn/cli/bench.py",
        "/Users/someone/benchmarks/muninn/src/muninn/cli/bench.py",
    ],
)
def test_reading_the_scoring_code_and_the_fake_data_is_allowed(file_path: str) -> None:
    assert run_hook("Read", {"file_path": file_path}).returncode == 0


def test_a_symlink_into_the_answers_is_blocked(tmp_path: Path) -> None:
    link = tmp_path / "shortcut"
    link.symlink_to(REPOSITORY / "benchmarks" / "dev")

    assert (
        run_hook("Read", {"file_path": str(link / "answers" / "vampi.json")}).returncode == BLOCKED
    )


@pytest.mark.parametrize(
    "arguments",
    [
        {"pattern": "label", "path": "benchmarks"},
        {"pattern": "label", "path": "benchmarks/dev"},
        {"pattern": "label", "path": str(REPOSITORY / "benchmarks")},
        {"pattern": "label", "glob": "benchmarks/**/*.json"},
        {"pattern": "label", "path": "benchmarks", "glob": "dev/**"},
    ],
)
def test_searching_the_answers_is_blocked(arguments: dict[str, str]) -> None:
    assert run_hook("Grep", arguments).returncode == BLOCKED


@pytest.mark.parametrize(
    "arguments",
    [
        {"pattern": "benchmarks/dev/**"},
        {"pattern": "benchmarks/*/answers/*.json"},
        {"pattern": "benchmarks/{dev,holdout}/*"},
        {"pattern": "**/*.json", "path": "benchmarks"},
        {"pattern": "dev/answers/*.json", "path": "benchmarks"},
    ],
)
def test_listing_the_answers_is_blocked(arguments: dict[str, str]) -> None:
    assert run_hook("Glob", arguments).returncode == BLOCKED


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("Grep", {"pattern": "normalize", "path": "benchmarks/scoring"}),
        ("Grep", {"pattern": "normalize"}),
        ("Grep", {"pattern": "fakeshop", "path": "tests"}),
        ("Glob", {"pattern": "benchmarks/scoring/*.py"}),
        ("Glob", {"pattern": "tests/data/benchmark/dev/answers/*.json"}),
    ],
)
def test_searching_the_scoring_code_and_the_fake_data_is_allowed(
    tool: str, arguments: dict[str, str]
) -> None:
    assert run_hook(tool, arguments).returncode == 0


@pytest.mark.parametrize(
    "command",
    [
        "cat benchmarks/dev/answers/vampi.json",
        "head -c 200 ./benchmarks/holdout/answers/x.json",
        "grep -r label benchmarks/dev",
        "cat benchmarks/scoring/../dev/answers/vampi.json",
        "cat benchmarks/*/answers/*.json",
        "cat benchmarks/{dev,holdout}/answers/*",
        "cat 'benchmarks/dev/answers/vampi.json'",
        "git show HEAD:benchmarks/dev/answers/vampi.json",
        "python3 -c \"print(open('benchmarks/dev/answers/vampi.json').read())\"",
        "cd benchmarks && cat dev/answers/vampi.json",
        "rg label benchmarks",
        "find benchmarks -name '*.json'",
        "ls -R benchmarks",
        "tar cf - benchmarks | tar xf - -C /tmp",
        "cp -r benchmarks /tmp/copy",
        "FOO=1 cat ../benchmarks/dev/x",
    ],
)
def test_shell_commands_that_read_the_answers_are_blocked(command: str) -> None:
    result = bash(command)

    assert result.returncode == BLOCKED, command
    assert "benchmarks/dev and benchmarks/holdout" in result.stderr


@pytest.mark.parametrize(
    "command",
    [
        "uv run muninn bench run",
        "uv run muninn bench run --set dev --run 20261114-153012-7f3a",
        "uv run muninn bench report",
        "uv run muninn bench run --data-root benchmarks",
        "uv run python -m benchmarks.scoring.import_oml ~/OML/tests/data/auth_answers benchmarks",
        "uv run pytest tests/benchmark -q",
        "uv run ruff check benchmarks tests",
        "uv run mypy --strict",
        "cat benchmarks/scoring/score.py",
        "grep -rn normalize benchmarks/scoring",
        "git add benchmarks/scoring/score.py tests/data/benchmark/dev/answers/fakeshop.json",
        "git diff origin/main --stat -- benchmarks/scoring",
        "ls benchmarks",
        "ls tests/data/benchmark/dev/answers",
        "cat tests/data/benchmark/dev/answers/fakeshop.json",
    ],
)
def test_shell_commands_that_only_score_or_touch_code_are_allowed(command: str) -> None:
    result = bash(command)

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "command",
    [
        'gh issue create --title x --body "The hook guards benchmarks/dev"',
        'gh issue create --body="guards benchmarks/holdout" -t "about benchmarks/dev"',
        'git commit -m "mention benchmarks/dev/answers"',
        "cat > notes.md <<'EOF'\nit's about benchmarks/dev\nEOF",
        "gh pr create --body-file - <<EOF\nguards benchmarks/holdout\nEOF",
        "ls benchmarks benchmarks/scoring; git log --oneline -- benchmarks/scoring/import_oml.py",
        "ls ~/.muninn/benchmarks/sources",
        "ls /Users/someone/other/benchmarks/sources",
        "cd benchmarks && git status",
        "rg --files",
        "echo don't",
    ],
)
def test_text_and_unrelated_paths_are_not_mistaken_for_the_answers(command: str) -> None:
    result = bash(command)

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "command",
    [
        "cd /Users/someone/other-repo && find . -name '*x*'",
        "cd ~/elsewhere && fd crapi",
        "cd /Users/someone/other-repo; grep -r label .",
        "cd /tmp/x && cd - && ls",
        "(cd /tmp && grep -r label .)",
        "echo ok # it's fine",
        "uv run rg --files",
    ],
)
def test_a_cd_moves_the_directory_the_later_commands_are_judged_from(command: str) -> None:
    assert bash(command).returncode == 0, command


@pytest.mark.parametrize(
    "command",
    [
        f"cd {REPOSITORY} && cat benchmarks/dev/answers/x.json",
        f"cd /tmp && grep -r label {REPOSITORY}",
        "cd src && cd ../benchmarks/dev && ls",
        "cd benchmarks && cat dev/answers/x.json",
        f"cd /Users/someone/other-repo && cd {REPOSITORY} && find . -name '*.json'",
        "ls src && cat benchmarks/holdout/answers/x.json",
        "false || cat benchmarks/dev/answers/x.json",
        "cat < benchmarks/dev/answers/x.json",
        'gh issue create --body "$(cat benchmarks/dev/answers/x.json)"',
        "gh issue create --body-file benchmarks/dev/answers/x.json",
        "git grep label",
        "rg --no-ignore label",
        "rg -uu label .",
        "grep -r x .",
        "find . -name '*.json'",
        "tar czf x.tgz benchmarks",
        "cp -r benchmarks /tmp/x",
        "head benchmarks/holdout/answers/x.json",
        "cat 'benchmarks/dev/answers/x.json",
        "bash <<EOF\ncat benchmarks/dev/answers/x.json\nEOF",
        "cat <<EOF\n$(cat benchmarks/dev/answers/x.json)\nEOF",
        "git show -m HEAD:benchmarks/dev/answers/x.json",
        "printf '%s' \"$(grep -r label .)\"",
        "env grep -r label .",
        "command find . -name '*.json'",
        "(cd /tmp); grep -r label .",
        "cd /tmp && cd - && grep -r label .",
        "echo ready # status\ngrep -r label .",
        "grep $'don\\'t' benchmarks/*/answers/*.json",
    ],
)
def test_commands_that_reach_the_answers_stay_blocked(command: str) -> None:
    assert bash(command).returncode == BLOCKED, command


SCORING = REPOSITORY / "benchmarks" / "scoring"


@pytest.mark.parametrize(
    ("command", "cwd"),
    [
        ("cat ../dev/answers/example.json", SCORING),
        ("cat answers/example.json", REPOSITORY / "benchmarks" / "dev"),
        ("ls", REPOSITORY / "benchmarks" / "holdout" / "answers"),
        ("grep -r label .", REPOSITORY),
        ("grep -rn label ..", SCORING),
        ("find . -name '*.json'", REPOSITORY),
        ("find ../.. -name '*.json'", SCORING),
        ("du -a " + str(REPOSITORY), REPOSITORY / "src"),
    ],
)
def test_shell_commands_are_judged_from_their_working_directory(command: str, cwd: Path) -> None:
    assert bash(command, cwd=cwd).returncode == BLOCKED, command


@pytest.mark.parametrize(
    ("command", "cwd"),
    [
        ("cat score.py", SCORING),
        ("cat ../scoring/score.py", SCORING),
        ("rg -n status .", REPOSITORY),
        ("find src tests -name '*.py'", REPOSITORY),
        ("grep -rn label src", REPOSITORY),
        ("grep -n label README.md", REPOSITORY),
    ],
)
def test_shell_commands_that_stay_out_of_the_answers_are_allowed_from_any_directory(
    command: str, cwd: Path
) -> None:
    assert bash(command, cwd=cwd).returncode == 0, command


def test_ripgrep_is_told_to_skip_the_answers() -> None:
    ignored = (REPOSITORY / ".ignore").read_text().split()

    assert ignored == ["benchmarks/dev/", "benchmarks/holdout/"]


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="no system python3")
def test_the_hook_also_runs_on_the_older_system_python() -> None:
    call = {"tool_name": "Bash", "tool_input": {"command": "cat benchmarks/dev/x"}, "cwd": "."}

    result = subprocess.run(  # noqa: S603
        ["/usr/bin/python3", str(HOOK)],
        input=json.dumps(call),
        env=hook_environment(),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == BLOCKED, result.stderr


def test_the_override_in_the_session_environment_turns_the_hook_off() -> None:
    assert bash("cat benchmarks/dev/answers/vampi.json", allow=True).returncode == 0
    assert run_hook("Read", {"file_path": "benchmarks/dev/x"}, allow=True).returncode == 0


def test_setting_the_override_inside_the_command_does_not_turn_it_off() -> None:
    result = bash("MUNINN_BENCHMARK_DATA=allow cat benchmarks/dev/answers/vampi.json")

    assert result.returncode == BLOCKED


def test_a_relative_path_is_judged_from_the_working_directory(tmp_path: Path) -> None:
    elsewhere = tmp_path / "benchmarks" / "dev"
    elsewhere.mkdir(parents=True)

    assert (
        run_hook("Read", {"file_path": "dev/x.json"}, cwd=tmp_path / "benchmarks").returncode
        == BLOCKED
    )
    assert run_hook("Read", {"file_path": "dev/x.json"}, cwd=tmp_path).returncode == 0


def test_other_tools_are_not_judged() -> None:
    assert run_hook("Write", {"file_path": "benchmarks/dev/x.json"}).returncode == 0


def test_unreadable_input_does_not_block_and_says_so() -> None:
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK)],
        input="not json",
        env=hook_environment(),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "unreadable hook input" in result.stderr


def test_the_hook_is_registered_for_the_tools_it_judges() -> None:
    settings = json.loads((REPOSITORY / ".claude" / "settings.json").read_text())

    [entry] = [
        entry
        for entry in settings["hooks"]["PreToolUse"]
        if "block_benchmark_data.py" in entry["hooks"][0]["command"]
    ]

    assert set(entry["matcher"].split("|")) == {"Read", "Grep", "Glob", "Bash"}
    assert "block_benchmark_data.py" in entry["hooks"][0]["command"]
