from pathlib import Path

import pytest

from gates.pstack_support import PstackWorld, read_record, record_file


@pytest.fixture
def world(tmp_path: Path) -> PstackWorld:
    return PstackWorld(tmp_path)


@pytest.fixture
def gates_home(world: PstackWorld) -> Path:
    return world.home


def test_open_writes_the_record_of_the_session_and_prints_each_step_with_its_number(
    world: PstackWorld, gates_home: Path
) -> None:
    result = world.run("open", "feature", "--task", "make the gate")

    assert result.returncode == 0, result.stderr
    record = read_record(gates_home, "session-a")
    assert record["session"] == "session-a"
    assert record["playbook"] == "feature"
    assert record["task"] == "make the gate"
    assert record["history"] == []
    assert record["opened_at"]
    steps = record["steps"]
    assert isinstance(steps, list)
    assert [step["n"] for step in steps] == [1, 2, 3, 4, 5]
    assert all(step["mark"] is None and step["note"] is None for step in steps)
    for number in range(1, 6):
        assert f"{number}." in result.stdout, f"step {number} is printed"
    assert "Blocking first steps" in result.stdout


def test_a_step_keeps_its_indented_lines_and_stops_before_text_that_follows_a_blank_line(
    world: PstackWorld, gates_home: Path
) -> None:
    world.run("open", "feature", "--task", "t")

    steps = read_record(gates_home, "session-a")["steps"]

    assert isinstance(steps, list)
    third = steps[2]["text"]
    assert "Independent workstreams" in third
    assert "Verify" not in third
    fourth = steps[3]["text"]
    assert "wrapped line" in fourth
    assert "second indented line" in fourth
    assert "Verify" not in fourth
    fifth = steps[4]["text"]
    assert "Verify on the matching surface" in fifth
    assert "Code-coupled" not in fifth
    assert "Reply" not in fifth


def test_open_without_a_session_id_is_refused_and_writes_nothing(
    world: PstackWorld, gates_home: Path
) -> None:
    result = world.run("open", "feature", "--task", "t", session=None)

    assert result.returncode == 2
    assert "CLAUDE_CODE_SESSION_ID" in result.stderr
    assert not (gates_home / "pstack").exists()


def test_open_of_an_unknown_playbook_is_refused_and_lists_the_known_ones(
    world: PstackWorld, gates_home: Path
) -> None:
    result = world.run("open", "nonsense", "--task", "t")

    assert result.returncode == 2
    assert "feature" in result.stderr
    assert "investigation" in result.stderr
    assert not record_file(gates_home, "session-a").exists()


def test_open_of_a_playbook_with_no_numbered_steps_is_refused(
    world: PstackWorld, gates_home: Path
) -> None:
    result = world.run("open", "opening-a-pr", "--task", "t")

    assert result.returncode == 2
    assert "no numbered steps" in result.stderr
    assert not record_file(gates_home, "session-a").exists()


def test_open_with_an_empty_task_is_refused(world: PstackWorld, gates_home: Path) -> None:
    result = world.run("open", "feature", "--task", "  ")

    assert result.returncode == 2
    assert not record_file(gates_home, "session-a").exists()


def test_open_without_an_install_for_this_project_is_refused_and_says_where_it_looked(
    world: PstackWorld, gates_home: Path
) -> None:
    world.write_plugins(None)

    result = world.run("open", "feature", "--task", "t")

    assert result.returncode == 2
    assert "pstack@cursor-plugins" in result.stderr
    assert not record_file(gates_home, "session-a").exists()


def test_open_without_a_plugin_list_is_refused(world: PstackWorld, gates_home: Path) -> None:
    world.plugins.unlink()

    result = world.run("open", "feature", "--task", "t")

    assert result.returncode == 2
    assert not record_file(gates_home, "session-a").exists()


def test_open_again_keeps_the_earlier_open_whole_in_the_history_and_starts_a_new_list(
    world: PstackWorld, gates_home: Path
) -> None:
    world.run("open", "feature", "--task", "first goal")
    world.run("done", "1", "--note", "read the code")

    result = world.run("open", "investigation", "--task", "second goal")

    assert result.returncode == 0, result.stderr
    record = read_record(gates_home, "session-a")
    assert record["playbook"] == "investigation"
    assert record["task"] == "second goal"
    steps = record["steps"]
    assert isinstance(steps, list)
    assert [step["n"] for step in steps] == [1, 2]
    assert all(step["mark"] is None for step in steps)
    history = record["history"]
    assert isinstance(history, list)
    assert len(history) == 1
    assert history[0]["task"] == "first goal"
    assert history[0]["playbook"] == "feature"
    assert history[0]["steps"][0]["mark"] == "done"
    assert history[0]["steps"][0]["note"] == "read the code"


def test_each_session_has_its_own_record(world: PstackWorld, gates_home: Path) -> None:
    world.run("open", "feature", "--task", "a", session="session-a")
    world.run("open", "investigation", "--task", "b", session="session-b")

    assert read_record(gates_home, "session-a")["playbook"] == "feature"
    assert read_record(gates_home, "session-b")["playbook"] == "investigation"


def test_done_marks_the_step_with_its_note_and_prints_the_list(
    world: PstackWorld, gates_home: Path
) -> None:
    world.run("open", "feature", "--task", "t")

    result = world.run("done", "2", "--note", "ran the design agents")

    assert result.returncode == 0, result.stderr
    steps = read_record(gates_home, "session-a")["steps"]
    assert isinstance(steps, list)
    assert steps[1]["mark"] == "done"
    assert steps[1]["note"] == "ran the design agents"
    assert steps[0]["mark"] is None
    assert "done" in result.stdout
    assert "1." in result.stdout
    assert "5." in result.stdout


def test_skip_marks_the_step_with_its_reason(world: PstackWorld, gates_home: Path) -> None:
    world.run("open", "feature", "--task", "t")

    result = world.run("skip", "4", "--reason", "one file, no fan-out")

    assert result.returncode == 0, result.stderr
    steps = read_record(gates_home, "session-a")["steps"]
    assert isinstance(steps, list)
    assert steps[3]["mark"] == "skipped"
    assert steps[3]["note"] == "one file, no fan-out"
    assert "skipped" in result.stdout


def test_a_step_can_be_marked_again(world: PstackWorld, gates_home: Path) -> None:
    world.run("open", "feature", "--task", "t")
    world.run("skip", "2", "--reason", "later")

    world.run("done", "2", "--note", "did it after all")

    steps = read_record(gates_home, "session-a")["steps"]
    assert isinstance(steps, list)
    assert steps[1]["mark"] == "done"
    assert steps[1]["note"] == "did it after all"


@pytest.mark.parametrize("text", ["", "   "])
@pytest.mark.parametrize(
    ("verb", "option"), [("done", "--note"), ("skip", "--reason"), ("later", "--reason")]
)
def test_an_empty_note_or_reason_is_refused_and_the_step_stays_open(
    world: PstackWorld, gates_home: Path, verb: str, option: str, text: str
) -> None:
    world.run("open", "feature", "--task", "t")

    result = world.run(verb, "1", option, text)

    assert result.returncode == 2
    steps = read_record(gates_home, "session-a")["steps"]
    assert isinstance(steps, list)
    assert steps[0]["mark"] is None


@pytest.mark.parametrize("verb", ["done", "skip", "later"])
def test_an_unknown_step_is_refused_and_the_known_ones_are_named(
    world: PstackWorld, gates_home: Path, verb: str
) -> None:
    world.run("open", "feature", "--task", "t")
    option = "--note" if verb == "done" else "--reason"

    result = world.run(verb, "9", option, "why")

    assert result.returncode == 2
    assert "9" in result.stderr
    assert "1, 2, 3, 4, 5" in result.stderr


@pytest.mark.parametrize(
    "arguments",
    [
        ["done", "1", "--note", "x"],
        ["skip", "1", "--reason", "x"],
        ["later", "1", "--reason", "x"],
        ["status"],
    ],
)
def test_a_session_with_no_record_is_refused_and_told_to_open(
    world: PstackWorld, gates_home: Path, arguments: list[str]
) -> None:
    result = world.run(*arguments)

    assert result.returncode == 2
    assert "devgates.pstack open" in result.stderr
    assert not record_file(gates_home, "session-a").exists()


def test_status_prints_the_steps_with_their_marks(world: PstackWorld) -> None:
    world.run("open", "feature", "--task", "the task")
    world.run("done", "1", "--note", "read it")
    world.run("skip", "3", "--reason", "no fan-out")

    result = world.run("status")

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    first = next(line for line in lines if "1." in line)
    third = next(line for line in lines if "3." in line)
    second = next(line for line in lines if "2." in line)
    assert "done" in first
    assert "skipped" in third
    assert "done" not in second
    assert "skipped" not in second
    assert "the task" in result.stdout


def test_later_marks_a_step_that_happens_at_or_after_the_merge_and_keeps_the_reason(
    world: PstackWorld, gates_home: Path
) -> None:
    world.run("open", "feature", "--task", "t")

    result = world.run("later", "5", "--reason", "the PR is opened by devgates.post after this")

    assert result.returncode == 0, result.stderr
    steps = read_record(gates_home, "session-a")["steps"]
    assert isinstance(steps, list)
    assert steps[4]["mark"] == "later"
    assert steps[4]["note"] == "the PR is opened by devgates.post after this"
    assert "[later]" in result.stdout


def test_status_lists_a_later_step_as_open_beside_the_unmarked_ones(world: PstackWorld) -> None:
    world.run("open", "feature", "--task", "t")
    world.run("done", "1", "--note", "x")
    world.run("later", "5", "--reason", "after the merge")

    result = world.run("status")

    assert result.returncode == 0, result.stderr
    fifth = next(line for line in result.stdout.splitlines() if "5." in line)
    assert "later" in fifth
    assert "Open: 2, 3, 4, 5." in result.stdout


def test_a_later_step_can_be_marked_done_afterwards(world: PstackWorld, gates_home: Path) -> None:
    world.run("open", "feature", "--task", "t")
    world.run("later", "5", "--reason", "after the merge")

    result = world.run("done", "5", "--note", "the PR is merged")

    assert result.returncode == 0, result.stderr
    steps = read_record(gates_home, "session-a")["steps"]
    assert isinstance(steps, list)
    assert steps[4]["mark"] == "done"
    assert steps[4]["note"] == "the PR is merged"


def test_the_record_lands_in_the_main_checkout_whatever_devgates_home_says(
    world: PstackWorld, tmp_path: Path
) -> None:
    worktree = tmp_path / "a-worktree"
    world.repo.git("worktree", "add", "--quiet", "-b", "other", str(worktree))

    result = world.run("open", "feature", "--task", "t", cwd=worktree)

    assert result.returncode == 0, result.stderr
    assert (world.repo.path / ".audit" / "gates" / "pstack" / "session-a.json").is_file()
    assert not world.decoy.exists()
    assert not (worktree / ".audit").exists()
