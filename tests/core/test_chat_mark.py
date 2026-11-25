from datetime import UTC, datetime

import pytest

from muninn.core.models import (
    ChatKind,
    ChatMark,
    Run,
    RunStatus,
    chat_mark,
    chat_note,
    note_is_chat_mark,
    update_note,
)

SOURCE = "20261125-114504-e864"


def run_with(note: str | None) -> Run:
    return Run(
        id="20261125-120000-0001",
        project="demo",
        flow_name="scan",
        flow_sha256="0" * 64,
        source_snapshot="s",
        status=RunStatus.SUCCEEDED,
        started_at=datetime(2026, 11, 25, tzinfo=UTC),
        note=note,
    )


def test_a_note_made_for_a_question_is_read_back_as_its_node_and_source_run() -> None:
    note = chat_note("auth", SOURCE)

    assert note == f"chat with auth of {SOURCE}"
    assert chat_mark(run_with(note)) == ChatMark("auth", SOURCE, ChatKind.QUESTION)
    assert note_is_chat_mark(note)


@pytest.mark.parametrize(
    "note",
    [
        None,
        "",
        "base",
        "rerun of 20261125-114504-e864 from auth",
        f"chat with auth of {SOURCE} ",
        f" chat with auth of {SOURCE}",
        f"chat with auth of {SOURCE}\n",
        f"Chat with auth of {SOURCE}",
        "chat with auth of 20261125-114504-E864",
        "chat with auth of run-1",
        f"chat with two words of {SOURCE}",
        f"chat with  of {SOURCE}",
        f"chat with {'a' * 65} of {SOURCE}",
        f"label: chat with auth of {SOURCE}",
        f"update with auth of {SOURCE}",
        f"update by chat of {SOURCE}",
        f"update by chat with auth of {SOURCE} ",
        f" update by chat with auth of {SOURCE}",
        f"update by chat with auth of {SOURCE}\n",
        f"Update by chat with auth of {SOURCE}",
        "update by chat with auth of 20261125-114504-E864",
        "update by chat with auth of run-1",
        f"update by chat with two words of {SOURCE}",
        f"update by chat with  of {SOURCE}",
        f"update by chat with {'a' * 65} of {SOURCE}",
        f"label: update by chat with auth of {SOURCE}",
        f"update by update by chat with auth of {SOURCE}",
        f"chat with update by chat with auth of {SOURCE}",
    ],
)
def test_a_note_that_is_not_exactly_the_mark_of_a_question_or_an_update_is_no_mark(
    note: str | None,
) -> None:
    assert chat_mark(run_with(note)) is None
    assert note is None or not note_is_chat_mark(note)


def test_a_note_made_for_an_update_is_read_back_as_its_kind_node_and_source_run() -> None:
    note = update_note("auth", SOURCE)

    assert note == f"update by chat with auth of {SOURCE}"
    assert chat_mark(run_with(note)) == ChatMark("auth", SOURCE, ChatKind.UPDATE)
    assert note_is_chat_mark(note)


def test_the_note_of_a_question_keeps_its_text_and_has_the_kind_question() -> None:
    mark = chat_mark(run_with(f"chat with auth of {SOURCE}"))

    assert mark is not None
    assert mark.kind is ChatKind.QUESTION
    assert ChatMark("auth", SOURCE) == mark
