from pathlib import Path

import pytest

from devgates.merge_records import RecordError
from devgates.pstack import Record, Step, load_record, unfinished
from gates.pstack_support import record_file, write_record


def record(*marks: str | None) -> Record:
    steps = tuple(
        Step(number, f"step {number}", mark, None if mark is None else "x")  # type: ignore[arg-type]
        for number, mark in enumerate(marks, start=1)
    )
    return Record("s", "feature", "task", "2026-12-02T09:00:00+00:00", steps)


def test_unfinished_names_the_steps_with_no_mark_in_order() -> None:
    assert unfinished(record("done", None, "skipped", None)) == [2, 4]


def test_a_record_with_every_step_marked_has_nothing_unfinished() -> None:
    assert unfinished(record("done", "skipped")) == []


def test_load_gives_none_for_a_session_with_no_record(gates_home: Path) -> None:
    assert load_record("nobody") is None


def test_load_gives_back_what_was_written(gates_home: Path) -> None:
    write_record(gates_home, "session-a", ["done", None])

    loaded = load_record("session-a")

    assert loaded is not None
    assert unfinished(loaded) == [2]
    assert loaded.task == "a task"


def test_a_file_that_is_not_a_record_is_an_error_not_an_empty_record(gates_home: Path) -> None:
    record_file(gates_home, "session-a").parent.mkdir(parents=True)
    record_file(gates_home, "session-a").write_text("[1, 2]")

    with pytest.raises(RecordError):
        load_record("session-a")
