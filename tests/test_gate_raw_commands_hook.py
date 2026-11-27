import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
HOOK = REPOSITORY / ".claude" / "hooks" / "gate_raw_commands.py"
BLOCKED = 2

ROUND = "devgates.round"
POST = "devgates.post"
MERGE = "devgates.merge"

RAW_COMMANDS = {
    ROUND: [
        "muninn run start vampi --flow audit --budget 1",
        "muninn run resume 20261127-153012-7f3a",
        "muninn run rerun 20261127-153012-7f3a",
        "muninn node chat 20261127-153012-7f3a scan",
        "muninn bench scan dev --flow detect",
        "muninn bench rerun --set dev",
    ],
    "owner": ["muninn spend cap 30", "muninn spend uncap"],
    POST: [
        "gh issue create --title x --body y",
        "gh issue comment 5 --body-file f.md",
        "gh pr create --title x --body y",
        "gh pr comment 5 -b hi",
        "gh pr review 5 --approve",
        "gh issue edit 5 --body y",
        "gh issue edit 5 -b y",
        "gh pr edit 5 --body-file f.md",
        "gh pr edit 5 -F f.md",
        "gh issue edit 5 --title t",
        "gh pr edit 5 -t t",
        "gh issue edit 5 --milestone X --body=y",
        "gh issue close 5 -c done",
        "gh pr close 5 --comment done",
        "gh issue reopen 5 -c x",
        "gh pr reopen 5 --comment x",
        "gh api repos/o/r/issues/5/comments -f body=x",
        "gh api -X POST repos/o/r/issues",
        "gh api --method PATCH repos/o/r/pulls/5 -F state=closed",
        "gh api -XDELETE repos/o/r/issues/5",
        "gh api --method=POST repos/o/r/issues",
        "gh api graphql --raw-field query=x",
        "gh api repos/o/r/issues --input body.json",
        "gh api repos/o/r/issues -fbody=x",
    ],
    MERGE: ["gh pr merge 5", "gh pr merge 5 --squash --delete-branch"],
}
REFUSED = [(command, named) for named, commands in RAW_COMMANDS.items() for command in commands]

FORMS = {
    "plain": "{}",
    "uv run": "uv run {}",
    "uv run with a folder": "uv run --directory /x {}",
    "uv run with value options": "uv run --python 3.12 --with rich -- {}",
    "nohup in the background": "nohup {} > /dev/null 2>&1 &",
    "env": "env A=1 {}",
    "variable": "A=1 B=2 {}",
    "timeout": "timeout 600 {}",
    "timeout with options": "gtimeout -s KILL --foreground 10m {}",
    "nice and time": "time nice -n 5 {}",
    "sudo and xargs": "sudo -u x xargs -n 1 {}",
    "command and exec": "command exec {}",
    "after cd": "cd /x && {}",
    "after a semicolon": "echo hi; {}",
    "in a loop": "for i in 1 2; do {}; done",
    "in an if": "if true; then {}; fi",
    "in a subshell": "(cd /x && {})",
}


def in_form(command: str, form: str) -> str:
    return form.format(command, quoted=shlex.quote(command))


def hook_environment() -> dict[str, str]:
    return {**os.environ, "CLAUDE_PROJECT_DIR": str(REPOSITORY)}


def run_hook(
    tool: str, arguments: dict[str, Any], *, cwd: Path = REPOSITORY, python: str = sys.executable
) -> subprocess.CompletedProcess[str]:
    call = {"tool_name": tool, "tool_input": arguments, "cwd": str(cwd)}
    return subprocess.run(  # noqa: S603
        [python, str(HOOK)],
        input=json.dumps(call),
        env=hook_environment(),
        capture_output=True,
        text=True,
        check=False,
    )


def bash(command: str, *, cwd: Path = REPOSITORY) -> subprocess.CompletedProcess[str]:
    return run_hook("Bash", {"command": command}, cwd=cwd)


@pytest.mark.parametrize("form", FORMS.values(), ids=FORMS.keys())
@pytest.mark.parametrize(("command", "named"), REFUSED)
def test_a_raw_command_is_refused_in_every_form_and_the_refusal_names_what_to_use(
    command: str, named: str, form: str
) -> None:
    text = in_form(command, form)

    result = bash(text)

    assert result.returncode == BLOCKED, text
    assert named in result.stderr, text


@pytest.mark.parametrize(
    "command",
    [
        "python -m muninn run start vampi",
        "python3 -m muninn.cli.app run start vampi",
        "uv run python -m muninn run start vampi",
        "uv run python3.12 -u -m muninn.cli.app bench scan dev",
        "uv run -m muninn run start vampi",
        ".venv/bin/muninn run start vampi",
        "/Users/x/.local/bin/muninn node chat a b",
        "'muninn' run start vampi",
        "muninn --verbose run start vampi",
        "/opt/homebrew/bin/gh pr merge 5",
        "gh -R o/r pr merge 5",
        "gh pr -R o/r merge 5",
        "gh issue comment 5 -R o/r -b x",
        "echo 5 | xargs gh pr merge",
        "gh issue create --title x\ngh pr merge 5",
        "echo ok && muninn run start vampi &",
        "FOO=1 uv run muninn run start vampi --flow audit --budget 1 > r.txt 2> r.err &",
    ],
)
def test_other_ways_to_name_the_program_are_seen_through(command: str) -> None:
    assert bash(command).returncode == BLOCKED, command


ALLOWED = [
    "uv run python -m devgates.round freeze rule.md",
    "uv run python -m devgates.round start vampi --checkout /x",
    "nohup uv run python -m devgates.round start vampi --checkout /x > out.txt 2>&1 &",
    "uv run python -m devgates.post --source f.md -- issue comment 5 --body-file f.md",
    "uv run python -m devgates.post --source f.md -- pr create --title x --body-file f.md",
    "uv run python -m devgates.merge 5",
    "gh pr view 5",
    "gh pr view 5 --json body,title",
    "gh pr list --state open",
    "gh pr diff 5",
    "gh pr checks 5",
    "gh issue view 5 --comments",
    "gh issue list --label bug",
    "gh -R o/r pr view 5",
    "gh api repos/o/r/pulls/5",
    "gh api repos/o/r/pulls --paginate -H 'Accept: application/json' --jq '.[].number'",
    "gh api --method GET repos/o/r/pulls",
    "gh api -X GET repos/o/r/pulls",
    "gh label list",
    "gh issue edit 5 --milestone X --add-label y",
    "gh pr edit 5 --add-reviewer someone",
    "gh issue close 5",
    "gh pr close 5",
    "gh issue reopen 5",
    "gh api repos/o/r/milestones -f title=Gates",
    "gh api repos/{owner}/{repo}/milestones -f title='Audit flow'",
    "gh api repos/o/r/milestones/3 -X PATCH -f state=closed",
    "muninn run show 20261127-153012-7f3a",
    "muninn run list",
    "muninn run export 20261127-153012-7f3a --format sarif",
    "muninn node show 20261127-153012-7f3a scan",
    "muninn bench fetch",
    "muninn bench run --set dev",
    "muninn bench report",
    "muninn auth status",
    "muninn spend status",
    "muninn spend add 10",
    "muninn project list",
    "muninn project create x --path /y",
    "muninn project delete x",
    "uv run muninn run show x",
    "python3 -m muninn.cli.app run list",
    "uv run pytest tests -q",
    "uv run ruff check",
    "uv run mypy --strict",
    "uv sync",
    "git commit -m 'docs: the hook refuses muninn run start and gh pr merge'",
    'git commit -m "x" -m "muninn run start vampi"',
    "git push origin feat/x",
    "git status && git log --oneline | head -5",
    "grep -rn 'muninn run start' src",
    'rg "gh issue comment" docs',
    'echo "gh pr merge 5"',
    "echo gh pr merge 5",
    "printf '%s\\n' 'muninn run start x'",
    "cat > notes.md <<'EOF'\nmuninn run start x\ngh pr merge 5\nEOF",
    "git commit -F - <<EOF\nfeat: say that gh pr merge is refused\nEOF",
    "command -v gh",
    "which muninn",
    "ls .audit",
    "python3 -c 'print(1)'",
    "echo it's fine",
    "echo \"it's gh pr merge 5",
]


@pytest.mark.parametrize("command", ALLOWED)
def test_ordinary_work_and_reads_are_let_through(command: str) -> None:
    result = bash(command)

    assert result.returncode == 0, f"{command}: {result.stderr}"


@pytest.mark.parametrize(
    "command",
    [
        "echo it's fine; gh pr merge 5",
        "echo it's fine && muninn run start vampi",
        "echo it's fine || gh issue comment 5 -b x",
        "echo it's fine | gh pr merge",
        "echo it's fine\ngh pr merge 5",
        "echo 'unterminated\nuv run muninn run start vampi --budget 1",
    ],
)
def test_a_command_shlex_cannot_parse_is_refused_when_a_raw_command_stands_at_a_boundary(
    command: str,
) -> None:
    assert bash(command).returncode == BLOCKED, command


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


def test_no_environment_variable_turns_the_hook_off() -> None:
    call = {"tool_name": "Bash", "tool_input": {"command": "gh pr merge 5"}, "cwd": "."}
    environment = {
        **hook_environment(),
        "MUNINN_BENCHMARK_DATA": "allow",
        "DEVGATES_HOOK": "off",
        "DEVGATES_HOME": "/tmp/x",  # noqa: S108
    }

    result = subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK)],
        input=json.dumps(call),
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == BLOCKED


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="no system python3")
def test_the_hook_also_runs_on_the_older_system_python() -> None:
    result = run_hook("Bash", {"command": "uv run gh pr merge 5"}, python="/usr/bin/python3")

    assert result.returncode == BLOCKED, result.stderr
    assert MERGE in result.stderr
    assert run_hook("Bash", {"command": "gh pr view 5"}, python="/usr/bin/python3").returncode == 0


def test_a_plain_command_is_answered_fast() -> None:
    runs = []
    for _ in range(5):
        started = time.perf_counter()
        bash("uv run pytest tests -q && gh pr view 5")
        runs.append(time.perf_counter() - started)

    assert min(runs) < 0.3, runs
