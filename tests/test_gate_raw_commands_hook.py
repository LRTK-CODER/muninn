import json
import os
import re
import shlex
import shutil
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
WAIT = "wait for a file the job writes when it ends"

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
    WAIT: [
        'pgrep -f "devgates.checks"',
        'while pgrep -f "devgates.checks" >/dev/null; do sleep 20; done',
        "until ! pgrep -f devgates.checks > /dev/null; do sleep 5; done",
        "pgrep --full foo",
        "pgrep -fl foo",
        "pgrep -lf foo",
        "pgrep -af foo",
        "pgrep -u lrtk -f foo",
        "pkill -f foo",
        "pkill --full foo",
        "pkill -9 -f foo",
        "pkill -KILL -f foo",
    ],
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
    "pgrep codex",
    "pgrep -l codex",
    "pgrep -x codex",
    "pgrep -u lrtk codex",
    "pgrep -F run.pid",
    "pkill codex",
    "pkill -9 codex",
    "until [ -f run.done ]; do sleep 30; done",
    'echo "pgrep -f foo"',
    "grep -rn 'pgrep -f' .claude",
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


SHELL_FORMS = {
    "bash -c": "bash -c {quoted}",
    "zsh -lc": "zsh -lc {quoted}",
    "sh with options": "sh -e -o pipefail -c {quoted}",
    "bash with a combined flag": "/bin/bash -ec {quoted}",
    "eval": "eval {quoted}",
    "behind uv run": "uv run bash -c {quoted}",
    "behind nohup": "nohup bash -c {quoted} > /dev/null 2>&1 &",
    "behind env": "env A=1 sh -c {quoted}",
    "after cd": "cd /x && zsh -c {quoted}",
    "twice": "bash -c {quoted_twice}",
}


@pytest.mark.parametrize("form", SHELL_FORMS.values(), ids=SHELL_FORMS.keys())
@pytest.mark.parametrize(("command", "named"), REFUSED)
def test_a_raw_command_inside_a_shell_string_is_refused(
    command: str, named: str, form: str
) -> None:
    text = form.format(
        quoted=shlex.quote(command), quoted_twice=shlex.quote(f"sh -c {shlex.quote(command)}")
    )

    result = bash(text)

    assert result.returncode == BLOCKED, text
    assert named in result.stderr, text


@pytest.mark.parametrize(
    "command",
    [
        "bash -c 'gh pr view 5 && uv run pytest'",
        "bash -c 'echo gh pr merge 5'",
        "sh -c 'git commit -m \"muninn run start\"'",
        "zsh -c 'grep -rn \"gh pr merge\" docs'",
        "eval 'ls -la'",
        "bash -c 'echo it'\"'\"'s fine'",
        "bash --version",
        "bash",
        "sh -c",
    ],
)
def test_a_shell_string_without_a_raw_command_is_let_through(command: str) -> None:
    result = bash(command)

    assert result.returncode == 0, f"{command}: {result.stderr}"


@pytest.mark.parametrize(
    "command",
    [
        "bash <<EOF\nmuninn run start vampi\nEOF",
        "bash -s <<'EOF'\ngh pr merge 5\nEOF",
        "cat <<EOF | sh\ngh issue comment 5 -b x\nEOF",
        "cat <<EOF | bash -e\nuv run muninn run start vampi\nEOF",
    ],
)
def test_a_heredoc_fed_to_a_shell_is_read_as_commands(command: str) -> None:
    assert bash(command).returncode == BLOCKED, command


SCRIPT = """#!/bin/zsh
# Usage: round.sh <checkout> <flow> <round> <budget>  (it's a script)
set -u
checkout=$1
apps=(
  vampi
  other
)
one() {{
  local app=$1
  date -u '+%Y-%m-%dT%H:%M:%SZ' > $D/$app-start.txt
{in_function}
  echo $? > $D/$app-exit.txt
}}
cd $checkout
i=0
for app in $apps; do
{in_loop}
  i=$((i+1))
  if (( i % 3 == 0 )); then wait; fi
done
wait
"""
RAW_LINE = "  uv run muninn run start $app --flow audit --budget 1 > $D/$app-run.txt 2>&1 &"
SAFE_LINE = "  uv run muninn run show $app > $D/$app-run.txt"
IN_FUNCTION = SCRIPT.format(in_function=RAW_LINE, in_loop="  one $app &")
IN_LOOP = SCRIPT.format(in_function=SAFE_LINE, in_loop=RAW_LINE)
SAFE_SCRIPT = SCRIPT.format(in_function=SAFE_LINE, in_loop="  one $app &")


def script_at(tmp_path: Path, text: str, name: str = "round.sh") -> Path:
    path = tmp_path / ".audit" / "x" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.mark.parametrize("text", [IN_FUNCTION, IN_LOOP], ids=["in a function", "in a loop"])
@pytest.mark.parametrize(
    "form",
    [
        "zsh {path} a b c",
        "bash {path}",
        "sh {path} a",
        "bash -x {path}",
        "source {path}",
        ". {path}",
        "{path} a b c",
        "nohup {path} a b c > out.txt 2>&1 &",
        "env A=1 {path}",
        "uv run {path}",
        "cd /x && zsh {path}",
    ],
)
def test_a_script_with_a_raw_command_in_it_is_refused_when_it_is_run(
    tmp_path: Path, text: str, form: str
) -> None:
    path = script_at(tmp_path, text)

    result = bash(form.format(path=path))

    assert result.returncode == BLOCKED, form
    assert ROUND in result.stderr


def test_a_script_is_found_from_the_working_directory_of_the_call(tmp_path: Path) -> None:
    script_at(tmp_path, IN_FUNCTION)

    assert bash("zsh .audit/x/round.sh a b c", cwd=tmp_path).returncode == BLOCKED
    assert bash("./.audit/x/round.sh", cwd=tmp_path).returncode == BLOCKED
    assert bash("cd .audit/x && zsh round.sh", cwd=tmp_path).returncode == BLOCKED
    assert bash("zsh .audit/x/round.sh a b c", cwd=tmp_path / "elsewhere").returncode == 0


def test_a_script_with_a_continued_line_is_read(tmp_path: Path) -> None:
    path = script_at(tmp_path, "uv run muninn \\\n  run start vampi \\\n  --budget 1\n")

    assert bash(f"zsh {path}").returncode == BLOCKED


@pytest.mark.parametrize(
    "form", ["zsh {path} a b c", "bash {path}", "source {path}", "{path} a", "nohup {path} &"]
)
def test_a_script_with_no_raw_command_is_let_through(tmp_path: Path, form: str) -> None:
    path = script_at(tmp_path, SAFE_SCRIPT)

    result = bash(form.format(path=path))

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "text",
    [
        "# uv run muninn run start vampi\n",
        "echo 'muninn run start vampi'\n",
        "cat > notes.md <<EOF\nmuninn run start vampi\ngh pr merge 5\nEOF\n",
        "git commit -m 'gh pr merge 5 is refused'\n",
        "grep -rn 'gh pr merge' docs\n",
    ],
)
def test_text_in_a_script_that_is_not_a_command_is_let_through(tmp_path: Path, text: str) -> None:
    path = script_at(tmp_path, text)

    assert bash(f"zsh {path}").returncode == 0, text


def test_a_script_is_followed_one_level_only(tmp_path: Path) -> None:
    inner = script_at(tmp_path, "uv run muninn run start vampi\n", "inner.sh")
    outer = script_at(tmp_path, f"zsh {inner}\n{inner}\nsource {inner}\n", "outer.sh")

    assert bash(f"zsh {outer}").returncode == 0
    assert bash(f"zsh {inner}").returncode == BLOCKED


def test_a_shell_string_inside_a_script_is_read(tmp_path: Path) -> None:
    path = script_at(tmp_path, "bash -c 'uv run muninn run start vampi'\n")

    assert bash(f"zsh {path}").returncode == BLOCKED


@pytest.mark.parametrize("kind", ["missing", "directory", "too large", "not utf-8", "python"])
def test_a_file_that_cannot_be_read_as_a_script_is_let_through(tmp_path: Path, kind: str) -> None:
    path = tmp_path / "x.sh"
    line = b"uv run muninn run start vampi\n"
    if kind == "directory":
        path.mkdir()
    elif kind == "too large":
        path.write_bytes(line + b"# padding\n" * 25_000)
    elif kind == "not utf-8":
        path.write_bytes(line + b"\xff\xfe\n")
    elif kind == "python":
        path.write_bytes(b"#!/usr/bin/env python3\n" + line)

    result = bash(f"zsh {path}" if kind != "python" else str(path))

    assert result.returncode == 0, kind


def test_a_program_that_is_a_file_is_not_read_as_a_script() -> None:
    result = bash("/bin/ls /tmp && /usr/bin/env true && /usr/bin/git status")

    assert result.returncode == 0, result.stderr


WORKTREE = REPOSITORY / ".claude" / "worktrees" / "g99-other"


@pytest.mark.parametrize("tool", ["Write", "Edit"])
@pytest.mark.parametrize(
    ("file_path", "cwd"),
    [
        (str(REPOSITORY / ".audit" / "gates" / "rounds" / "x" / "verdict.json"), REPOSITORY),
        (str(REPOSITORY / ".audit" / "gates" / "rounds" / "x" / "verdict.json"), WORKTREE),
        (".audit/gates/rounds/x/verdict.json", REPOSITORY),
        ("rounds/x/verdict.json", REPOSITORY / ".audit" / "gates"),
        ("../gates/ledger.jsonl", REPOSITORY / ".audit" / "other"),
        (".audit/other/../gates/rounds/x/rule.md", REPOSITORY),
        (str(REPOSITORY / ".audit" / "gates" / "slots.json"), REPOSITORY / "src"),
        (str(WORKTREE / ".audit" / "gates" / "x.json"), WORKTREE),
    ],
)
def test_writing_the_records_of_the_gates_is_refused(tool: str, file_path: str, cwd: Path) -> None:
    result = run_hook(tool, {"file_path": file_path}, cwd=cwd)

    assert result.returncode == BLOCKED, file_path
    assert "devgates" in result.stderr
    assert ".audit/gates/" in result.stderr


def test_writing_through_a_symlink_into_the_records_is_refused(tmp_path: Path) -> None:
    records = tmp_path / ".audit" / "gates"
    records.mkdir(parents=True)
    (tmp_path / "shortcut").symlink_to(records)

    result = run_hook("Write", {"file_path": str(tmp_path / "shortcut" / "x.json")}, cwd=tmp_path)

    assert result.returncode == BLOCKED


@pytest.mark.parametrize("tool", ["Write", "Edit"])
@pytest.mark.parametrize(
    ("file_path", "cwd"),
    [
        (str(REPOSITORY / ".audit" / "other" / "x.txt"), REPOSITORY),
        (".audit/other/x.txt", REPOSITORY),
        (".audit/gates.txt", REPOSITORY),
        (".audit/gates-notes/x.md", REPOSITORY),
        ("gates/x.json", REPOSITORY / ".audit" / "other"),
        ("src/devgates/gates/x.py", REPOSITORY),
        ("devgates/round.py", REPOSITORY),
        ("docs/audit/gates/x.md", REPOSITORY),
        (str(WORKTREE / "tests" / "gates" / "test_x.py"), WORKTREE),
    ],
)
def test_writing_anything_else_is_let_through(tool: str, file_path: str, cwd: Path) -> None:
    result = run_hook(tool, {"file_path": file_path}, cwd=cwd)

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("tool", ["Read", "Grep", "Glob"])
def test_reading_the_records_is_let_through(tool: str) -> None:
    arguments = {"file_path": ".audit/gates/rounds/x/verdict.json", "pattern": "x"}

    assert run_hook(tool, arguments).returncode == 0


def test_a_write_call_without_a_path_is_let_through() -> None:
    assert run_hook("Write", {}).returncode == 0
    assert run_hook("Write", {"file_path": None}).returncode == 0


def test_the_hook_is_registered_for_the_tools_it_judges_and_the_earlier_entry_stays() -> None:
    settings = json.loads((REPOSITORY / ".claude" / "settings.json").read_text())

    benchmark, gate = settings["hooks"]["PreToolUse"]

    assert set(benchmark["matcher"].split("|")) == {"Read", "Grep", "Glob", "Bash"}
    assert benchmark["hooks"] == [
        {
            "type": "command",
            "command": 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/block_benchmark_data.py"',
        }
    ]
    assert set(gate["matcher"].split("|")) == {"Bash", "Write", "Edit", "NotebookEdit"}
    assert gate["hooks"] == [
        {
            "type": "command",
            "command": 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/gate_raw_commands.py"',
        }
    ]
    assert settings["enabledPlugins"]["pstack@cursor-plugins"] is True
    assert "Read(./benchmarks/dev/**)" in settings["permissions"]["deny"]


@pytest.mark.parametrize("command", RAW_COMMANDS[POST])
def test_the_refusal_for_a_post_says_how_the_text_and_its_evidence_are_given(
    command: str,
) -> None:
    result = bash(command)

    assert result.returncode == BLOCKED, command
    assert "--body-file <message file>" in result.stderr, command
    assert "--source <evidence file>" in result.stderr, command
    assert "same gh arguments" not in result.stderr, command


@pytest.mark.parametrize(
    "command",
    [
        "gh api repos/o/milestones-service/issues/5/comments -f body=x",
        "gh api repos/o/r/milestones-service -X POST",
        "gh api repos/o/milestones/issues -f body=x",
        "gh api repos/milestones/r/issues -f body=x",
        "gh api repos/o/r/issues/milestones -X POST",
        "gh api repos/o/r/milestones/3/issues -X POST",
        "gh api repos/o/r/milestones/abc -X PATCH -f state=closed",
        "gh api repos/o/r/milestones/3/4 -X PATCH",
        "gh api milestones -f title=x",
        "gh api repos/milestones -f title=x",
        "gh api orgs/o/milestones -f title=x",
        "gh api repos/o/r/issues -f title=x -H 'X: repos/o/r/milestones'",
    ],
)
def test_a_write_through_gh_api_is_refused_when_the_path_is_not_a_milestone_endpoint(
    command: str,
) -> None:
    result = bash(command)

    assert result.returncode == BLOCKED, command
    assert POST in result.stderr


@pytest.mark.parametrize(
    "command",
    [
        "gh api repos/o/r/milestones -f title=Gates",
        "gh api repos/o/r/milestones/3 -X PATCH -f state=closed",
        "gh api /repos/o/r/milestones/12 --method DELETE",
        "gh api repos/{owner}/{repo}/milestones -f title=x",
        "gh api repos/{owner}/{repo}/milestones/12 --method PATCH -f state=closed",
        "gh api -X POST repos/o/r/milestones -f title=x",
        "gh api repos/o/r/milestones/ -f title=x",
    ],
)
def test_a_write_to_the_milestone_endpoints_is_let_through(command: str) -> None:
    result = bash(command)

    assert result.returncode == 0, f"{command}: {result.stderr}"


def uv_run_options_with_a_value() -> list[str]:
    uv = shutil.which("uv") or "uv"
    helps = [
        subprocess.run(  # noqa: S603
            [uv, *arguments, "--help"], capture_output=True, text=True, check=True
        ).stdout
        for arguments in (["run"], [])
    ]
    found: set[str] = set()
    for line in "\n".join(helps).splitlines():
        match = re.match(r"\s+(?:(-[A-Za-z]), )?(--[a-z0-9-]+) <", line)
        if match:
            found.update(name for name in match.groups() if name)
    return sorted(found)


@pytest.mark.skipif(shutil.which("uv") is None, reason="no uv")
def test_every_option_of_uv_run_that_takes_a_value_is_skipped_with_its_value() -> None:
    options = uv_run_options_with_a_value()

    assert {"--directory", "-w", "--no-group"} <= set(options)
    missed = [
        option
        for option in options
        if bash(f"uv run {option} value gh pr merge 5").returncode != BLOCKED
    ]
    assert not missed, missed


@pytest.mark.parametrize(
    "command",
    [
        "uv run -w rich muninn run start vampi --budget 1",
        "uv run -w rich -- gh pr merge 5",
        "uv run --no-group dev gh pr merge 5",
        "uv run --no-extra docs muninn spend cap 30",
        "uv run -C key=value gh issue comment 5 -b x",
        "uv run --exclude-newer-package rich=2026-01-01 gh pr merge 5",
        "uv run --allow-insecure-host example.org gh pr merge 5",
        "uv run -w a --no-group b -p 3.12 nohup gh pr merge 5",
    ],
)
def test_a_short_option_of_uv_run_and_a_group_option_take_their_value(command: str) -> None:
    assert bash(command).returncode == BLOCKED, command


@pytest.mark.parametrize(
    "command",
    [
        "gh pr close 5 -dc 'text'",
        "gh pr close 5 -dcdone",
        "gh pr close 5 -d -c text",
        "gh issue close 5 -c done",
        "gh issue reopen 5 -c text",
        "gh pr reopen 5 -c text",
        "gh api -iX POST repos/o/r/issues",
        "gh api -iXPOST repos/o/r/issues",
        "gh api -iXDELETE repos/o/r/issues/5",
        "gh api --paginate -iX PATCH repos/o/r/pulls/5",
        "gh api -if body=x repos/o/r/issues/5/comments",
        "gh api -iFbody=@f.md repos/o/r/issues/5/comments",
        "gh api -ifbody=x repos/o/r/issues/5/comments",
        "gh pr edit 5 -tb",
        "gh pr edit 5 -bx",
        "gh issue edit 5 -F f.md",
    ],
)
def test_a_cluster_of_short_flags_is_read_letter_by_letter(command: str) -> None:
    result = bash(command)

    assert result.returncode == BLOCKED, command
    assert POST in result.stderr


@pytest.mark.parametrize(
    "command",
    [
        "gh pr close 5 -d",
        "gh issue close 5 -rnot_planned",
        "gh issue close 5 -rc",
        "gh api -i repos/o/r/pulls/5",
        "gh api -iH 'Accept: application/json' repos/o/r/pulls/5",
        "gh api -iqX repos/o/r/pulls",
        "gh api -iq '.[].number' repos/o/r/pulls",
        "gh api -it X repos/o/r/pulls",
        "gh api -iXGET repos/o/r/pulls",
        "gh issue edit 5 -lbug",
        "gh issue edit 5 -mFoo",
        "gh pr edit 5 -rtom",
    ],
)
def test_a_cluster_of_short_flags_that_takes_its_value_before_the_letter_is_let_through(
    command: str,
) -> None:
    result = bash(command)

    assert result.returncode == 0, f"{command}: {result.stderr}"


@pytest.mark.parametrize(
    "form",
    [
        "uv run --directory {checkout} zsh round.sh a b c",
        "uv run --directory={checkout} bash round.sh",
        "uv run --python 3.12 --directory {checkout} -- zsh round.sh",
        "uv --directory {checkout} run zsh round.sh",
        "uv run --directory {checkout} ./round.sh a",
        "nohup uv run --directory {checkout} zsh round.sh > out.txt 2>&1 &",
        "uv run --directory checkout zsh round.sh",
        "cd {checkout}/.. && uv run --directory checkout zsh round.sh",
    ],
)
def test_a_script_is_read_from_the_folder_that_uv_run_directory_leaves(
    tmp_path: Path, form: str
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "round.sh").write_text(IN_FUNCTION)
    (tmp_path / "elsewhere").mkdir()

    result = bash(form.format(checkout=checkout), cwd=tmp_path)

    assert result.returncode == BLOCKED, form
    assert ROUND in result.stderr


@pytest.mark.parametrize(
    "form",
    [
        "uv run --directory {other} zsh round.sh",
        "uv run --project {checkout} zsh round.sh",
        "uv run --package {checkout} zsh round.sh",
        "uv run --directory elsewhere zsh round.sh",
        "uv run zsh round.sh",
    ],
)
def test_a_script_is_not_read_from_a_folder_that_uv_run_did_not_move_to(
    tmp_path: Path, form: str
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "round.sh").write_text(IN_FUNCTION)
    other = tmp_path / "elsewhere"
    other.mkdir()

    result = bash(form.format(checkout=checkout, other=other), cwd=tmp_path)

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "command",
    [
        "ls # see also; gh pr merge 5",
        "ls # see also && muninn run start vampi",
        "ls # gh pr merge 5",
        "ls ;# gh pr merge 5; gh pr merge 6",
        "git status # then: gh pr merge 5 | cat",
        "# gh pr merge 5; muninn run start x\nls",
        "echo hi # it's here\nls",
        "echo hi # it's here; gh pr merge 5\nls -la",
        'echo hi # say "gh pr merge 5\n',
        "(ls # gh pr merge 5\n)",
        "echo a#b # gh pr merge 5; gh issue comment 5 -b x",
    ],
)
def test_a_shell_comment_is_not_a_command(command: str) -> None:
    result = bash(command)

    assert result.returncode == 0, f"{command}: {result.stderr}"


@pytest.mark.parametrize(
    "command",
    [
        "ls # it's here\nbash -c 'gh pr merge 5'",
        "ls # it's here\nuv run bash -c 'muninn run start vampi --budget 1'",
        "ls # don't\nxargs -n1 sh -c 'gh pr merge $0'",
        "echo \\# x; gh pr merge 5",
        "echo 'a' #c\ngh pr merge 5",
        'echo "#"; gh pr merge 5',
        "echo a#b; gh pr merge 5",
        "echo $#; gh pr merge 5",
        "echo ${#x}; gh pr merge 5",
        "echo # a\ngh pr merge 5",
        "ls # a\nmuninn run start vampi # b",
    ],
)
def test_a_command_next_to_a_comment_or_a_hash_that_is_not_one_is_still_refused(
    command: str,
) -> None:
    assert bash(command).returncode == BLOCKED, command


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ls # see also; gh pr merge 5\n", 0),
        ("echo hi # it's; gh pr merge 5\nls\n", 0),
        ("# it's a script\nls\n", 0),
        ("ls # it's here\nbash -c 'uv run muninn run start vampi'\n", BLOCKED),
        ("# it's a script\nuv run muninn run start vampi &\n", BLOCKED),
    ],
)
def test_comments_in_a_script_are_not_commands(tmp_path: Path, text: str, expected: int) -> None:
    path = script_at(tmp_path, text)

    assert bash(f"zsh {path}").returncode == expected, text


@pytest.mark.parametrize(
    "command",
    [
        'X="$(gh pr merge 5)"',
        'echo "$(muninn run start a --flow audit --budget 1)"',
        'echo "$(uv run muninn run start a)"',
        'echo "$(nohup muninn run start a &)"',
        'echo "$(cd /x && gh pr merge 5)"',
        'echo "$(echo hi; gh issue comment 5 -b y)"',
        'echo "$(gh api repos/o/r/issues -f title=x)"',
        'echo "a $(date) b $(gh pr merge 5)"',
        'echo "$(echo "$(gh pr merge 5)")"',
        "echo \"$(echo 'it'\"'\"'s' # c\ngh pr merge 5)\"",
        'git commit -m "$(gh pr merge 5)"',
        'gh issue view "$(gh issue comment 5 -b y)"',
        'for x in "$(muninn node chat a b)"; do :; done',
        "X=`gh pr merge 5`",
        'X="`gh pr merge 5`"',
        'echo "text `muninn run start a --budget 1` text"',
        "echo `echo \\`gh pr merge 5\\``",
        "X=$(gh pr merge 5)",
        "echo $(gh pr merge 5)",
        "echo $(echo $(gh pr merge 5))",
        "echo \"$(bash -c 'gh pr merge 5')\"",
        'echo "$(zsh -c "gh pr merge 5")"',
    ],
)
def test_a_command_inside_a_substitution_is_judged_as_a_command(command: str) -> None:
    result = bash(command)

    assert result.returncode == BLOCKED, command


@pytest.mark.parametrize(
    "command",
    [
        "echo '$(gh pr merge 5)'",
        "echo 'a `gh pr merge 5` b'",
        'echo "\\$(gh pr merge 5)"',
        'echo "\\`gh pr merge 5\\`"',
        "git commit -m 'docs: the hook refuses `gh pr merge 5` and $(muninn run start x)'",
        'X="$(gh pr view 5)"',
        'echo "$(date) $(git status --short)"',
        'echo "$((1 + 2))"',
        'BODY="$(cat body.md)"',
        "gh pr view \"$(gh pr list --json number -q '.[0].number')\"",
        "git commit -m \"$(cat <<'EOF'\nfeat: say that gh pr merge 5 is refused\n"
        'muninn run start x\nEOF\n)"',
        "git commit -m \"$(cat <<'EOF'\n$(gh pr merge 5)\n`muninn run start x`\nEOF\n)\"",
        "echo \"$(echo 'a ) b')\"",
        'echo "cost: $5 and $HOME"',
        'echo "$(echo it\'s)"',
    ],
)
def test_text_that_only_looks_like_a_substitution_is_let_through(command: str) -> None:
    result = bash(command)

    assert result.returncode == 0, f"{command}: {result.stderr}"


def test_a_substitution_in_a_script_is_judged_as_a_command(tmp_path: Path) -> None:
    unsafe = script_at(tmp_path, 'id="$(gh pr merge 5)"\necho "$id"\n')
    safe = script_at(tmp_path, 'id="$(gh pr view 5)"\necho "$id"\n', "safe.sh")

    assert bash(f"zsh {unsafe}").returncode == BLOCKED
    assert bash(f"zsh {safe}").returncode == 0


MESSAGE_SCRIPTS = {
    "a double-quoted message": (
        'git commit -q -m "docs: say what the hook refuses\n\ngh pr merge 5 is refused.\n'
        'muninn run start vampi\nand more"\ngit push\n'
    ),
    "a single-quoted message": "git commit -m 'a\ngh pr merge 5\nb'\n",
    "an echo": 'echo "one\nuv run muninn run start vampi --budget 1\ntwo"\n',
    "a message with an apostrophe": 'git commit -m "it\'s here\ngh issue comment 5 -b x\nend"\n',
    "a message after a continued line": 'git commit \\\n  -m "a\ngh pr merge 5\nb"\n',
    "a message in a substitution": 'id="$(echo "a\ngh pr merge 5\nb")"\n',
    "a message in a loop": 'for i in 1 2; do\n  echo "x\nmuninn run start $i\ny"\ndone\n',
}


@pytest.mark.parametrize("text", MESSAGE_SCRIPTS.values(), ids=MESSAGE_SCRIPTS.keys())
def test_a_line_of_a_multi_line_message_in_a_script_is_not_a_command(
    tmp_path: Path, text: str
) -> None:
    path = script_at(tmp_path, text)

    result = bash(f"zsh {path}")

    assert result.returncode == 0, f"{text!r}: {result.stderr}"


@pytest.mark.parametrize("text", MESSAGE_SCRIPTS.values(), ids=MESSAGE_SCRIPTS.keys())
def test_a_raw_command_after_a_multi_line_message_in_a_script_is_still_refused(
    tmp_path: Path, text: str
) -> None:
    path = script_at(tmp_path, text + "uv run muninn run start vampi --budget 1 &\n")

    result = bash(f"zsh {path}")

    assert result.returncode == BLOCKED, f"{text!r}: {result.stderr}"
    assert ROUND in result.stderr


def test_a_bash_command_with_a_multi_line_message_is_judged_the_same_way() -> None:
    message = 'git commit -m "a\ngh pr merge 5\nb"'

    assert bash(message).returncode == 0
    assert bash(message + "\ngh pr merge 5").returncode == BLOCKED
