import threading
import time
from pathlib import Path

import pytest

from devgates import pstack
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


def test_a_step_marked_later_is_still_unfinished() -> None:
    assert unfinished(record("done", "later", None, "skipped")) == [2, 3]


def test_a_record_with_every_step_marked_has_nothing_unfinished() -> None:
    assert unfinished(record("done", "skipped")) == []


def test_load_gives_none_for_a_session_with_no_record(pstack_records: Path) -> None:
    assert load_record("nobody") is None


def test_load_gives_back_what_was_written(pstack_records: Path) -> None:
    write_record(pstack_records, "session-a", ["done", None])

    loaded = load_record("session-a")

    assert loaded is not None
    assert unfinished(loaded) == [2]
    assert loaded.task == "a task"


def test_a_file_that_is_not_a_record_is_an_error_not_an_empty_record(
    pstack_records: Path,
) -> None:
    record_file(pstack_records, "session-a").parent.mkdir(parents=True)
    record_file(pstack_records, "session-a").write_text("[1, 2]")

    with pytest.raises(RecordError):
        load_record("session-a")


def test_two_marks_made_at_the_same_time_are_both_kept(
    pstack_records: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_record(pstack_records, "session-a", [None, None, None])
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-a")
    save = pstack.save_record

    def slow_save(found: Record) -> None:
        time.sleep(0.3)
        save(found)

    monkeypatch.setattr(pstack, "save_record", slow_save)
    errors: list[BaseException] = []

    def mark(number: int) -> None:
        try:
            pstack.mark_step(number, "done", f"note {number}")
        except BaseException as error:  # noqa: BLE001
            errors.append(error)

    first = threading.Thread(target=mark, args=(1,))
    second = threading.Thread(target=mark, args=(2,))
    first.start()
    time.sleep(0.1)
    second.start()
    first.join()
    second.join()

    assert errors == []
    kept = load_record("session-a")
    assert kept is not None
    assert [step.mark for step in kept.steps] == ["done", "done", None]
