import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
HOOKS = REPOSITORY / ".githooks"

PYPROJECT = """\
[project]
name = "throwaway"
version = "0"

[tool.ruff]
line-length = 100

[tool.mypy]
strict = true
files = ["pkg"]
"""

CALLS_A_METHOD_ON_AN_OPTIONAL = """\
def shout(text: str | None) -> str:
    return text.upper()
"""
UNFORMATTED = "VALUE=1\n"
UNUSED_IMPORT = "import os\n"
CLEAN = "VALUE = 1\n"

needs_gitleaks = pytest.mark.skipif(
    shutil.which("gitleaks") is None, reason="the hook runs gitleaks last and refuses without it"
)


def environment() -> dict[str, str]:
    kept = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("GIT_") and name != "VIRTUAL_ENV"
    }
    tools = str(Path(sys.executable).parent)
    return {
        **kept,
        "PATH": os.pathsep.join((tools, kept.get("PATH", ""))),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }


def git(folder: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(folder), *arguments],  # noqa: S607
        env=environment(),
        capture_output=True,
        text=True,
        check=False,
    )


def head(folder: Path) -> str:
    return git(folder, "rev-parse", "HEAD").stdout.strip()


@pytest.fixture
def work_tree(tmp_path: Path) -> Path:
    folder = tmp_path / "tree"
    (folder / "pkg").mkdir(parents=True)
    (folder / "pyproject.toml").write_text(PYPROJECT)
    (folder / "pkg" / "__init__.py").write_text("")
    git(folder, "init", "-q", "-b", "feat/x")
    git(folder, "config", "user.name", "Test")
    git(folder, "config", "user.email", "test@example.com")
    git(folder, "add", ".")
    assert git(folder, "commit", "-q", "-m", "chore: start").returncode == 0
    git(folder, "config", "core.hooksPath", str(HOOKS))
    return folder


def commit(folder: Path, name: str, text: str) -> subprocess.CompletedProcess[str]:
    (folder / name).write_text(text)
    git(folder, "add", name)
    return git(folder, "commit", "-q", "-m", "feat: change")


@pytest.mark.parametrize(
    ("text", "check"),
    [
        (CALLS_A_METHOD_ON_AN_OPTIONAL, "mypy"),
        (UNFORMATTED, "ruff format"),
        (UNUSED_IMPORT, "ruff check"),
    ],
    ids=["mypy", "ruff format", "ruff check"],
)
def test_a_staged_python_file_that_fails_a_check_is_not_committed_and_the_check_is_named(
    work_tree: Path, text: str, check: str
) -> None:
    before = head(work_tree)

    result = commit(work_tree, "pkg/mod.py", text)

    assert result.returncode != 0, result.stderr
    assert check in result.stderr, result.stderr
    assert head(work_tree) == before, "a commit was made"


def test_the_output_of_the_failed_check_is_shown(work_tree: Path) -> None:
    result = commit(work_tree, "pkg/mod.py", CALLS_A_METHOD_ON_AN_OPTIONAL)

    assert 'Item "None" of "str | None" has no attribute "upper"' in result.stderr, result.stderr


@needs_gitleaks
def test_a_staged_python_file_that_passes_the_checks_is_committed(work_tree: Path) -> None:
    before = head(work_tree)

    result = commit(work_tree, "pkg/mod.py", CLEAN)

    assert result.returncode == 0, result.stderr
    assert head(work_tree) != before, "no commit was made"


@needs_gitleaks
def test_the_checks_run_only_when_a_python_file_is_staged(work_tree: Path) -> None:
    (work_tree / "pkg" / "broken.py").write_text(CALLS_A_METHOD_ON_AN_OPTIONAL)
    before = head(work_tree)

    result = commit(work_tree, "notes.md", "text\n")

    assert result.returncode == 0, result.stderr
    assert head(work_tree) != before, "no commit was made"


def test_a_commit_on_main_is_still_refused(work_tree: Path) -> None:
    git(work_tree, "branch", "-m", "main")
    before = head(work_tree)

    result = commit(work_tree, "pkg/mod.py", CLEAN)

    assert result.returncode != 0
    assert "do not commit on main" in result.stderr, result.stderr
    assert head(work_tree) == before, "a commit was made"


def test_a_staged_python_file_with_unstaged_edits_is_not_committed(work_tree: Path) -> None:
    before = head(work_tree)
    (work_tree / "pkg" / "fine.py").write_text("VALUE = 1\n")
    git(work_tree, "add", "pkg/fine.py")
    (work_tree / "pkg" / "fine.py").write_text("VALUE = 2\n")

    result = git(work_tree, "commit", "-q", "-m", "feat: change")

    assert result.returncode != 0
    assert "unstaged" in result.stderr
    assert head(work_tree) == before
