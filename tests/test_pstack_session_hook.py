import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from gates.pstack_support import PstackWorld
from gates.test_merge_repo import Repo
from test_gate_raw_commands_hook import FORMS, HOOK, hook_environment, in_form

BLOCKED = 2
SESSION = "11111111-aaaa-bbbb-cccc-222222222222"

REFUSED_WITHOUT_A_RECORD = [
    "git commit -m x",
    "git commit --amend --no-edit",
    "git -C /somewhere commit -m x",
    "git -c user.name=x commit -m x",
    "git push",
    "git push origin feat/x",
    "git push --force-with-lease origin feat/x",
    "/usr/bin/git push",
    "python -m devgates.post --source f.txt -- issue comment 5 --body-file m.md",
    "python3 -m devgates.merge 5",
    "python -mdevgates.merge 5",
    "python3 -mdevgates.post --source f.txt -- issue comment 5 --body-file m.md",
    "python -Im devgates.round start name --checkout /x",
    "python -W error -m devgates.merge 5",
    "git --config-env user.name=NAME commit -m x",
    "git --config-env=user.name=NAME push",
    "python -u -m devgates.merge 5 -- --delete-branch",
    "python -m devgates.round freeze rule.md",
    "python -m devgates.round start name --checkout /x",
    "python -m devgates.round post name --notes n.md",
    ".venv/bin/python -m devgates.merge 5",
]
ONE_PER_KIND = [
    "git commit -m x",
    "git push origin feat/x",
    "python -m devgates.post --source f.txt -- issue comment 5 --body-file m.md",
    "python3 -m devgates.merge 5",
    "python -m devgates.round start name --checkout /x",
]
ALLOWED_WITHOUT_A_RECORD = [
    "git status",
    "git log -5 --oneline",
    "git diff HEAD",
    "git add -A",
    "git branch -a",
    "git worktree list",
    "git fetch origin",
    "gh pr view 5",
    "gh pr list",
    "gh issue view 5",
    "python -m devgates.pstack open feature --task x",
    "python -m devgates.pstack status",
    "python -m devgates.checks",
    "python -m devgates.review",
    "python -m devgates.round read name",
    "python -m devgates.round status name",
    "pytest -q",
    "echo git commit",
    "grep 'git push' notes.md",
    "ls -la",
]


class Place:
    """A repository with a worktree inside it, a worktree beside it, and a folder outside any."""

    def __init__(self, tmp_path: Path) -> None:
        self.repo = Repo(tmp_path / "main")
        self.inside = self.repo.path / ".claude" / "worktrees" / "inner"
        self.beside = tmp_path / "beside"
        self.repo.git("worktree", "add", "--quiet", "-b", "inner", str(self.inside))
        self.repo.git("worktree", "add", "--quiet", "-b", "beside", str(self.beside))
        self.other = Repo(tmp_path / "other-repository")
        self.elsewhere = tmp_path / "elsewhere"
        self.elsewhere.mkdir()

    def open_pstack(self, session: str = SESSION) -> None:
        records = self.repo.path / ".audit" / "gates" / "pstack"
        records.mkdir(parents=True, exist_ok=True)
        (records / f"{session}.json").write_text(json.dumps({"session": session}))


@pytest.fixture(scope="module")
def made_place(tmp_path_factory: pytest.TempPathFactory) -> Place:
    return Place(tmp_path_factory.mktemp("session-gate").resolve())


@pytest.fixture
def place(made_place: Place) -> Place:
    shutil.rmtree(made_place.repo.path / ".audit", ignore_errors=True)
    return made_place


def call(
    tool: str,
    arguments: dict[str, Any],
    cwd: Path,
    session: str | None = SESSION,
    python: str = sys.executable,
    project: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    payload: dict[str, Any] = {"tool_name": tool, "tool_input": arguments, "cwd": str(cwd)}
    if session is not None:
        payload["session_id"] = session
    environment = hook_environment()
    environment.pop("CLAUDE_PROJECT_DIR", None)
    if project is not None:
        environment["CLAUDE_PROJECT_DIR"] = str(project)
    return subprocess.run(  # noqa: S603
        [python, str(HOOK)],
        input=json.dumps(payload),
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def bash(
    command: str, cwd: Path, session: str | None = SESSION, project: Path | None = None
) -> subprocess.CompletedProcess[str]:
    return call("Bash", {"command": command}, cwd, session, project=project)


@pytest.mark.parametrize("command", REFUSED_WITHOUT_A_RECORD)
def test_a_session_that_has_not_opened_pstack_is_refused_and_the_refusal_names_the_command(
    place: Place, command: str
) -> None:
    result = bash(command, place.repo.path)

    assert result.returncode == BLOCKED, command
    assert "devgates.pstack open" in result.stderr, command
    assert "start-pstack" in result.stderr, command


@pytest.mark.parametrize("form", FORMS.values(), ids=FORMS.keys())
@pytest.mark.parametrize("command", ONE_PER_KIND)
def test_a_session_that_has_not_opened_pstack_is_refused_in_every_form(
    place: Place, command: str, form: str
) -> None:
    text = in_form(command, form)

    assert bash(text, place.repo.path).returncode == BLOCKED, text


@pytest.mark.parametrize(
    "command",
    [
        "uv run python -m devgates.merge 5",
        "uv run -m devgates.post --source f.txt -- issue comment 5 --body-file m.md",
        "uv run --directory /x python3 -m devgates.round start name --checkout /x",
        "nohup uv run python -m devgates.round freeze rule.md > /dev/null 2>&1 &",
        "cd /x && git commit -m x",
        "bash -c 'git push origin feat/x'",
        "echo done; git commit -m 'text with devgates.merge in it'",
    ],
)
def test_a_command_behind_a_prefix_or_a_shell_is_refused_without_a_record(
    place: Place, command: str
) -> None:
    assert bash(command, place.repo.path).returncode == BLOCKED, command


@pytest.mark.parametrize("command", ALLOWED_WITHOUT_A_RECORD)
def test_reads_answers_and_the_pstack_command_are_let_through_without_a_record(
    place: Place, command: str
) -> None:
    result = bash(command, place.repo.path)

    assert result.returncode == 0, (command, result.stderr)


@pytest.mark.parametrize("command", REFUSED_WITHOUT_A_RECORD)
def test_the_same_commands_are_let_through_once_the_session_has_a_record(
    place: Place, command: str
) -> None:
    place.open_pstack()

    result = bash(command, place.repo.path)

    assert result.returncode == 0, (command, result.stderr)


@pytest.mark.parametrize("form", FORMS.values(), ids=FORMS.keys())
def test_a_command_in_any_form_is_let_through_once_the_session_has_a_record(
    place: Place, form: str
) -> None:
    place.open_pstack()
    text = in_form("python3 -m devgates.merge 5", form)

    assert bash(text, place.repo.path).returncode == 0, text


def test_the_record_of_another_session_does_not_open_this_one(place: Place) -> None:
    place.open_pstack("another-session")

    assert bash("git commit -m x", place.repo.path).returncode == BLOCKED


def test_a_command_the_hook_refused_before_stays_refused_with_a_record(place: Place) -> None:
    place.open_pstack()

    for command in ("gh pr merge 5", "gh pr create --title x --body y", "muninn run start vampi"):
        assert bash(command, place.repo.path).returncode == BLOCKED, command


def test_a_call_with_no_session_id_is_let_through(place: Place) -> None:
    assert bash("git commit -m x", place.repo.path, session=None).returncode == 0
    result = call(
        "Edit", {"file_path": str(place.repo.path / "src" / "x.py")}, place.repo.path, None
    )
    assert result.returncode == 0


def test_a_call_from_a_folder_with_no_repository_and_no_project_folder_is_let_through(
    place: Place,
) -> None:
    assert bash("git commit -m x", place.elsewhere).returncode == 0
    result = call("Edit", {"file_path": str(place.repo.path / "src" / "x.py")}, place.elsewhere)
    assert result.returncode == 0


@pytest.mark.parametrize("folder", ["inside", "beside"])
def test_a_call_from_a_worktree_finds_the_record_in_the_main_checkout(
    place: Place, folder: str
) -> None:
    worktree = getattr(place, folder)

    assert bash("git commit -m x", worktree).returncode == BLOCKED

    place.open_pstack()

    assert bash("git commit -m x", worktree).returncode == 0


@pytest.mark.parametrize("tool", ["Write", "Edit", "NotebookEdit"])
@pytest.mark.parametrize(
    "path",
    [
        "src/muninn/core/a.py",
        "src/new/folder/not/yet/there.py",
        "CLAUDE.md",
        "tests/test_x.py",
        "devgates/pstack.py",
        ".claude/hooks/gate_raw_commands.py",
        ".claude/rules/writing.md",
        "docs/decisions/0080-x.md",
        "docs/handoffs/x.md",
        "docs/handoff-notes.md",
        ".audit-notes/x.md",
        ".auditor/x.md",
    ],
)
@pytest.mark.parametrize("where", ["repo", "inside", "beside"])
def test_an_edit_of_the_repository_is_refused_without_a_record_and_the_refusal_names_the_command(
    place: Place, tool: str, path: str, where: str
) -> None:
    root = {"repo": place.repo.path, "inside": place.inside, "beside": place.beside}[where]
    key = "notebook_path" if tool == "NotebookEdit" else "file_path"

    absolute = call(tool, {key: str(root / path)}, root)
    relative = call(tool, {key: path}, root)

    for result in (absolute, relative):
        assert result.returncode == BLOCKED, (tool, path, where)
        assert "devgates.pstack open" in result.stderr
        assert "start-pstack" in result.stderr


@pytest.mark.parametrize("tool", ["Write", "Edit"])
@pytest.mark.parametrize(
    "path",
    [
        ".audit/note.md",
        ".audit/pstack-gate/brief.md",
        ".audit/new/folder/x.md",
        "docs/handoff/2026-12-02-0900-x.md",
        "docs/handoff/new-folder/x.md",
    ],
)
@pytest.mark.parametrize("where", ["repo", "inside", "beside"])
def test_notes_and_handoffs_may_be_written_without_a_record(
    place: Place, tool: str, path: str, where: str
) -> None:
    root = {"repo": place.repo.path, "inside": place.inside, "beside": place.beside}[where]

    result = call(tool, {"file_path": str(root / path)}, root)

    assert result.returncode == 0, (tool, path, where, result.stderr)


def test_the_records_of_the_gates_stay_refused_with_a_record(place: Place) -> None:
    place.open_pstack()

    result = call(
        "Write",
        {"file_path": str(place.repo.path / ".audit" / "gates" / "x.json")},
        place.repo.path,
    )

    assert result.returncode == BLOCKED
    assert ".audit/gates/" in result.stderr


@pytest.mark.parametrize("where", ["repo", "inside", "beside"])
def test_an_edit_is_let_through_once_the_session_has_a_record(place: Place, where: str) -> None:
    root = {"repo": place.repo.path, "inside": place.inside, "beside": place.beside}[where]
    place.open_pstack()

    for tool in ("Write", "Edit"):
        result = call(tool, {"file_path": str(root / "src" / "a.py")}, root)
        assert result.returncode == 0, result.stderr


def test_a_file_outside_the_repository_is_let_through_without_a_record(place: Place) -> None:
    for path in (
        place.elsewhere / "x.py",
        place.other.path / "src" / "x.py",
        Path("~").expanduser() / "x-not-in-a-repo.txt",
    ):
        result = call("Write", {"file_path": str(path)}, place.repo.path)
        assert result.returncode == 0, (path, result.stderr)


def test_a_symlink_into_the_repository_does_not_hide_an_edit(place: Place) -> None:
    link = place.elsewhere / "shortcut"
    link.symlink_to(place.repo.path / "src", target_is_directory=True)
    (place.repo.path / "src").mkdir()

    result = call("Write", {"file_path": str(link / "a.py")}, place.elsewhere)

    assert result.returncode == 0, "cwd outside the repository means nothing to gate"
    result = call("Write", {"file_path": str(link / "a.py")}, place.repo.path)
    assert result.returncode == BLOCKED


@pytest.mark.parametrize("tool", ["Read", "Grep", "Glob"])
def test_reading_is_let_through_without_a_record(place: Place, tool: str) -> None:
    arguments = {"file_path": str(place.repo.path / "src" / "a.py"), "pattern": "x"}

    assert call(tool, arguments, place.repo.path).returncode == 0


def test_a_write_call_without_a_path_is_let_through_without_a_record(place: Place) -> None:
    assert call("Write", {}, place.repo.path).returncode == 0
    assert call("Write", {"file_path": None}, place.repo.path).returncode == 0


def test_a_plain_command_with_a_session_id_is_answered_fast(place: Place) -> None:
    runs = []
    for _ in range(5):
        started = time.perf_counter()
        bash("uv run pytest tests -q && gh pr view 5", place.repo.path)
        runs.append(time.perf_counter() - started)

    assert min(runs) < 0.3, runs


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="no system python3")
def test_the_gate_also_runs_on_the_older_system_python(place: Place) -> None:
    refused = call(
        "Bash", {"command": "git commit -m x"}, place.repo.path, python="/usr/bin/python3"
    )
    edit = call(
        "Edit",
        {"file_path": str(place.repo.path / "a.py")},
        place.repo.path,
        python="/usr/bin/python3",
    )
    place.open_pstack()
    allowed = call(
        "Bash", {"command": "git commit -m x"}, place.repo.path, python="/usr/bin/python3"
    )

    assert refused.returncode == BLOCKED, refused.stderr
    assert edit.returncode == BLOCKED, edit.stderr
    assert allowed.returncode == 0, allowed.stderr


def test_no_environment_variable_turns_the_session_gate_off(place: Place) -> None:
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": "git commit -m x"},
        "cwd": str(place.repo.path),
        "session_id": SESSION,
    }
    environment = {
        **hook_environment(),
        "MUNINN_BENCHMARK_DATA": "allow",
        "DEVGATES_HOOK": "off",
        "DEVGATES_HOME": str(place.elsewhere),
        "CLAUDE_CODE_SESSION_ID": "another",
        "CLAUDE_PROJECT_DIR": str(place.repo.path),
    }

    result = subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK)],
        input=json.dumps(payload),
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == BLOCKED


@pytest.mark.parametrize("tool", ["Write", "Edit", "NotebookEdit"])
@pytest.mark.parametrize("where", ["repo", "inside", "beside"])
def test_an_edit_from_a_folder_outside_git_is_refused_when_the_file_is_in_the_project(
    place: Place, tool: str, where: str
) -> None:
    root = {"repo": place.repo.path, "inside": place.inside, "beside": place.beside}[where]
    key = "notebook_path" if tool == "NotebookEdit" else "file_path"

    result = call(tool, {key: str(root / "src" / "a.py")}, place.elsewhere, project=place.repo.path)

    assert result.returncode == BLOCKED, (tool, where, result.stderr)
    assert "devgates.pstack open" in result.stderr


def test_a_relative_path_is_read_against_the_folder_of_the_call(place: Place) -> None:
    relative = Path("..") / place.repo.path.name / "src" / "a.py"

    refused = call("Edit", {"file_path": str(relative)}, place.elsewhere, project=place.repo.path)
    other = Path("..") / place.other.path.name / "src" / "a.py"
    let_through = call("Edit", {"file_path": str(other)}, place.elsewhere, project=place.repo.path)

    assert refused.returncode == BLOCKED, refused.stderr
    assert let_through.returncode == 0, let_through.stderr


def test_an_edit_from_outside_git_is_let_through_with_a_record_a_note_or_another_repository(
    place: Place,
) -> None:
    project = place.repo.path
    place.open_pstack()
    with_a_record = call(
        "Edit", {"file_path": str(project / "src" / "a.py")}, place.elsewhere, project=project
    )
    shutil.rmtree(project / ".audit")
    note = call(
        "Write", {"file_path": str(project / ".audit" / "n.md")}, place.elsewhere, project=project
    )
    handoff = call(
        "Write",
        {"file_path": str(project / "docs" / "handoff" / "n.md")},
        place.elsewhere,
        project=project,
    )
    another = call(
        "Write",
        {"file_path": str(place.other.path / "src" / "a.py")},
        place.elsewhere,
        project=project,
    )
    outside = call(
        "Write", {"file_path": str(place.elsewhere / "a.py")}, place.elsewhere, project=project
    )

    for result in (with_a_record, note, handoff, another, outside):
        assert result.returncode == 0, result.stderr


def test_the_project_folder_names_the_repository_when_the_call_runs_in_another_one(
    place: Place,
) -> None:
    result = call(
        "Edit",
        {"file_path": str(place.repo.path / "src" / "a.py")},
        place.other.path,
        project=place.repo.path,
    )

    assert result.returncode == BLOCKED, result.stderr


def test_a_project_folder_that_is_a_worktree_names_the_main_checkout_for_the_record(
    place: Place,
) -> None:
    place.open_pstack()

    result = call(
        "Edit",
        {"file_path": str(place.beside / "src" / "a.py")},
        place.elsewhere,
        project=place.inside,
    )

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("target", ["repo", "inside", "beside"])
@pytest.mark.parametrize("verb", ["commit -m x", "push origin feat/x"])
def test_git_with_a_folder_option_is_judged_against_the_repository_of_that_folder(
    place: Place, target: str, verb: str
) -> None:
    folder = {"repo": place.repo.path, "inside": place.inside, "beside": place.beside}[target]
    command = f"git -C {folder} {verb}"

    refused = bash(command, place.elsewhere, project=place.repo.path)
    place.open_pstack()
    allowed = bash(command, place.elsewhere, project=place.repo.path)

    assert refused.returncode == BLOCKED, refused.stderr
    assert "devgates.pstack open" in refused.stderr
    assert allowed.returncode == 0, allowed.stderr


def test_git_with_a_relative_folder_option_is_read_against_the_folder_of_the_call(
    place: Place,
) -> None:
    command = f"git -C ../{place.repo.path.name} commit -m x"

    result = bash(command, place.elsewhere, project=place.repo.path)

    assert result.returncode == BLOCKED, result.stderr


def test_git_aimed_at_a_folder_that_cannot_be_placed_is_judged_against_the_project(
    place: Place,
) -> None:
    command = f"git -C {place.elsewhere / 'missing'} commit -m x"

    refused = bash(command, place.elsewhere, project=place.repo.path)
    place.open_pstack()
    allowed = bash(command, place.elsewhere, project=place.repo.path)

    assert refused.returncode == BLOCKED, refused.stderr
    assert allowed.returncode == 0, allowed.stderr


def test_a_shipping_command_from_a_folder_outside_git_is_judged_against_the_project(
    place: Place,
) -> None:
    command = "python3 -m devgates.merge 5"

    refused = bash(command, place.elsewhere, project=place.repo.path)
    place.open_pstack()
    allowed = bash(command, place.elsewhere, project=place.repo.path)

    assert refused.returncode == BLOCKED, refused.stderr
    assert allowed.returncode == 0, allowed.stderr


def test_git_in_another_repository_is_not_judged_by_the_record_of_the_project(
    place: Place,
) -> None:
    command = f"git -C {place.other.path} commit -m x"

    result = bash(command, place.repo.path, project=place.repo.path)

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("target", ["repo", "inside", "beside"])
@pytest.mark.parametrize("verb", ["commit -m x", "push origin feat/x"])
@pytest.mark.parametrize(
    "options",
    [
        "--git-dir {folder}/.git --work-tree {folder}",
        "--work-tree {folder} --git-dir {folder}/.git",
        "--work-tree={folder}",
        "--git-dir={folder}/.git",
        "-C {elsewhere} --work-tree {folder}",
        "--git-dir {elsewhere}/x.git --work-tree {folder}",
        "-C {folder}",
    ],
)
def test_git_aimed_by_a_git_dir_or_a_work_tree_is_judged_against_that_repository(
    place: Place, target: str, verb: str, options: str
) -> None:
    folder = {"repo": place.repo.path, "inside": place.inside, "beside": place.beside}[target]
    command = f"git {options.format(folder=folder, elsewhere=place.elsewhere)} {verb}"

    refused = bash(command, place.elsewhere, project=place.repo.path)
    place.open_pstack()
    allowed = bash(command, place.elsewhere, project=place.repo.path)

    assert refused.returncode == BLOCKED, (command, refused.stderr)
    assert "devgates.pstack open" in refused.stderr
    assert allowed.returncode == 0, (command, allowed.stderr)


@pytest.mark.parametrize("variable", ["GIT_WORK_TREE", "GIT_DIR"])
def test_git_aimed_by_an_environment_assignment_is_judged_against_that_repository(
    place: Place, variable: str
) -> None:
    value = place.repo.path if variable == "GIT_WORK_TREE" else place.repo.path / ".git"
    commands = [
        f"{variable}={value} git commit -m x",
        f"env {variable}={value} git commit -m x",
        f"cd {place.elsewhere} && {variable}={value} git push",
    ]

    refused = [bash(command, place.elsewhere, project=place.repo.path) for command in commands]
    place.open_pstack()
    allowed = [bash(command, place.elsewhere, project=place.repo.path) for command in commands]

    for command, result in zip(commands, refused, strict=True):
        assert result.returncode == BLOCKED, (command, result.stderr)
    for command, result in zip(commands, allowed, strict=True):
        assert result.returncode == 0, (command, result.stderr)


@pytest.mark.parametrize(
    "options",
    [
        "--git-dir {other}/.git --work-tree {other}",
        "--work-tree {other}",
        "--git-dir={other}/.git",
        "-C {elsewhere} --work-tree {other}",
        "--work-tree {other} -C {project}",
    ],
)
def test_git_aimed_at_another_repository_by_an_option_is_not_judged_by_the_cwd_repository(
    place: Place, options: str
) -> None:
    command = "git " + options.format(
        other=place.other.path, elsewhere=place.elsewhere, project=place.repo.path
    )

    result = bash(command + " commit -m x", place.repo.path, project=place.repo.path)

    assert result.returncode == 0, (command, result.stderr)


def test_a_work_tree_in_an_assignment_is_not_judged_by_the_cwd_repository(place: Place) -> None:
    command = f"GIT_WORK_TREE={place.other.path} git commit -m x"

    result = bash(command, place.repo.path, project=place.repo.path)

    assert result.returncode == 0, result.stderr


def test_the_work_tree_decides_before_the_git_dir_and_the_git_dir_before_the_folder_option(
    place: Place,
) -> None:
    other, project = place.other.path, place.repo.path
    toward_other = f"git --git-dir {project}/.git --work-tree {other} commit -m x"
    toward_project = f"git -C {other} --git-dir {project}/.git commit -m x"

    assert bash(toward_other, project, project=project).returncode == 0
    assert bash(toward_project, other, project=project).returncode == BLOCKED


def test_what_devgates_pstack_open_writes_is_what_the_hook_reads(tmp_path: Path) -> None:
    world = PstackWorld(tmp_path)
    repository = world.repo.path
    session = "session-a"

    refused = bash("git commit -m x", repository, session=session, project=repository)
    opened = world.run("open", "feature", "--task", "round trip", session=session)
    allowed = bash("git commit -m x", repository, session=session, project=repository)

    assert refused.returncode == BLOCKED, refused.stderr
    assert opened.returncode == 0, opened.stderr
    assert allowed.returncode == 0, allowed.stderr
    assert not world.decoy.exists()


@pytest.mark.parametrize(
    "command",
    [
        "git --work-tree {project} commit -m x",
        "git --git-dir {project}/.git --work-tree {project} push",
        "git --git-dir={project}/.git commit -m x",
        "GIT_WORK_TREE={project} git commit -m x",
        "env GIT_DIR={project}/.git git push",
    ],
)
def test_git_aimed_at_the_project_from_another_repository_is_judged_against_the_project(
    place: Place, command: str
) -> None:
    text = command.format(project=place.repo.path)

    refused = bash(text, place.other.path, project=place.repo.path)
    place.open_pstack()
    allowed = bash(text, place.other.path, project=place.repo.path)

    assert refused.returncode == BLOCKED, (text, refused.stderr)
    assert allowed.returncode == 0, (text, allowed.stderr)
