import json
from pathlib import Path

import pytest

from gates.pstack_support import PstackWorld, read_record

KEY = "pstack@cursor-plugins"
OTHER_FEATURE = """### Feature

1. A step of the install that is not the project's.
2. Another one.
"""


@pytest.fixture
def world(tmp_path: Path) -> PstackWorld:
    return PstackWorld(tmp_path)


@pytest.fixture
def gates_home(world: PstackWorld) -> Path:
    return world.home


def make_install(root: Path, name: str, feature: str) -> Path:
    playbooks = root / name / "skills" / "poteto-mode" / "playbooks"
    playbooks.mkdir(parents=True)
    (playbooks / "feature.md").write_text(feature)
    return root / name


def write_entries(world: PstackWorld, entries: list[dict[str, str]]) -> None:
    world.plugins.write_text(json.dumps({"version": 2, "plugins": {KEY: entries}}))


def step_numbers(home: Path) -> list[int]:
    steps = read_record(home, "session-a")["steps"]
    assert isinstance(steps, list)
    return [step["n"] for step in steps]


def test_a_user_scoped_install_with_no_project_path_is_used_when_no_entry_names_the_project(
    world: PstackWorld, gates_home: Path, tmp_path: Path
) -> None:
    (world.repo.path / "src").mkdir()
    write_entries(
        world,
        [
            {"scope": "local", "projectPath": "/somewhere/else", "installPath": "/does/not/exist"},
            {"scope": "user", "installPath": str(world.install)},
        ],
    )

    result = world.run("open", "feature", "--task", "t", cwd=world.repo.path / "src")

    assert result.returncode == 0, result.stderr
    assert step_numbers(gates_home) == [1, 2, 3, 4, 5]


def test_the_entry_for_the_project_is_preferred_to_a_user_scoped_one(
    world: PstackWorld, gates_home: Path, tmp_path: Path
) -> None:
    user = make_install(tmp_path, "user-install", OTHER_FEATURE)
    write_entries(
        world,
        [
            {"scope": "user", "installPath": str(user)},
            {
                "scope": "project",
                "projectPath": str(world.repo.path.resolve()),
                "installPath": str(world.install),
            },
        ],
    )

    result = world.run("open", "feature", "--task", "t")

    assert result.returncode == 0, result.stderr
    assert step_numbers(gates_home) == [1, 2, 3, 4, 5]


def test_an_entry_with_no_project_path_that_is_not_user_scoped_is_never_taken_for_the_project(
    world: PstackWorld, gates_home: Path
) -> None:
    write_entries(world, [{"scope": "project", "installPath": str(world.install)}])

    result = world.run("open", "feature", "--task", "t")

    assert result.returncode == 2
    assert "pstack@cursor-plugins" in result.stderr
    assert not (gates_home / "pstack").exists()


def test_a_user_scoped_entry_in_the_list_is_not_needed_when_the_project_has_its_own(
    world: PstackWorld, gates_home: Path
) -> None:
    write_entries(
        world,
        [
            {"scope": "user", "installPath": "/does/not/exist"},
            {
                "scope": "project",
                "projectPath": str(world.repo.path.resolve()),
                "installPath": str(world.install),
            },
        ],
    )

    result = world.run("open", "feature", "--task", "t")

    assert result.returncode == 0, result.stderr
    assert step_numbers(gates_home) == [1, 2, 3, 4, 5]
