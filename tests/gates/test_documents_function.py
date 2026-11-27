import pytest

from devgates.documents import is_document


@pytest.mark.parametrize(
    "path",
    [
        "docs/decisions/0001-x.md",
        "docs/anything.txt",
        ".claude/rules/git-workflow.md",
        "README.md",
        "CLAUDE.md",
        "tests/data/benchmark/FORMAT.md",
        "devgates/NOTES.md",
    ],
)
def test_these_paths_are_documents(path: str) -> None:
    assert is_document(path)


@pytest.mark.parametrize(
    "path",
    [
        "src/muninn/flows/audit/task.md",
        "src/muninn/skills/x/SKILL.md",
        "src/muninn/core/a.py",
        "src/readme.md",
        "devgates/merge.py",
        ".claude/hooks/block.py",
        ".claude/settings.json",
        "tests/test_a.py",
    ],
)
def test_these_paths_are_not_documents(path: str) -> None:
    assert not is_document(path)
