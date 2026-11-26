import json
from pathlib import Path

import pytest

from muninn.core.ledger import Candidate
from muninn.flow.replies import Replies


def make(tmp_path: Path) -> Replies:
    replies = Replies(tmp_path / "node" / "bookkeeping")
    replies.start()
    return replies


def test_a_reply_that_is_one_json_value_is_kept_pretty_printed_as_json(tmp_path: Path) -> None:
    replies = make(tmp_path)

    shown = replies.keep("hunter-1", '{"units":[{"coverage_id":"a"}],"note":"café"}')

    assert shown == "/replies/hunter-1.json"
    text = (replies.folder / "hunter-1.json").read_text(encoding="utf-8")
    assert text == json.dumps(
        {"units": [{"coverage_id": "a"}], "note": "café"}, indent=2, ensure_ascii=False
    )
    assert len(text.splitlines()) > 5


def test_a_reply_that_is_not_one_json_value_is_kept_as_it_came(tmp_path: Path) -> None:
    replies = make(tmp_path)
    reply = '## Findings\n\n```json\n{"a": 1}\n```\n'

    shown = replies.keep("research-1", reply)

    assert shown == "/replies/research-1.md"
    assert (replies.folder / "research-1.md").read_text(encoding="utf-8") == reply
    assert not (replies.folder / "research-1.json").exists()


def test_json_with_a_constant_python_allows_but_json_does_not_is_kept_as_text(
    tmp_path: Path,
) -> None:
    replies = make(tmp_path)

    shown = replies.keep("a", '{"x": NaN}')

    assert shown == "/replies/a.md"


def test_the_reply_of_an_agent_is_read_back_with_the_name_of_its_file(tmp_path: Path) -> None:
    replies = make(tmp_path)
    replies.keep("hunter-1", '{"a": 1}')
    replies.keep("note", "plain text")

    assert replies.read("hunter-1") == json.dumps({"a": 1}, indent=2)
    assert replies.read("note") == "plain text"
    assert replies.read("nobody") is None
    assert replies.agents() == ["hunter-1", "note"]


def test_a_reply_with_text_that_cannot_be_written_as_utf_8_is_still_kept(tmp_path: Path) -> None:
    replies = make(tmp_path)

    replies.keep("odd", "broken \ud800 text")

    assert replies.read("odd") is not None


def test_no_temporary_file_is_left_in_the_folder(tmp_path: Path) -> None:
    replies = make(tmp_path)

    replies.keep("hunter-1", "{}")

    assert [path.name for path in replies.folder.iterdir()] == ["hunter-1.json"]


def test_the_candidates_are_remembered_by_fingerprint_and_a_later_hunter_takes_one_over(
    tmp_path: Path,
) -> None:
    replies = make(tmp_path)
    assert replies.candidates() == {}

    replies.remember({"fp-a": Candidate("Title A", "needs_validation", "hunter-1")})
    replies.remember(
        {
            "fp-a": Candidate("Title A again", "rejected", "hunter-2"),
            "fp-b": Candidate("Title B", "needs_validation", "hunter-2"),
        }
    )

    again = Replies(tmp_path / "node" / "bookkeeping")
    assert again.candidates() == {
        "fp-a": Candidate("Title A again", "rejected", "hunter-2"),
        "fp-b": Candidate("Title B", "needs_validation", "hunter-2"),
    }


def test_the_candidates_are_not_in_the_folder_the_main_agent_can_read(tmp_path: Path) -> None:
    replies = make(tmp_path)

    replies.remember({"fp-a": Candidate("Title A", "needs_validation", "hunter-1")})

    assert list(replies.folder.iterdir()) == []


def test_a_name_that_is_no_agent_id_reads_nothing_and_keeps_nothing(tmp_path: Path) -> None:
    replies = make(tmp_path)
    (replies.folder.parent / "outside.json").write_text('{"a": 1}', encoding="utf-8")

    assert replies.read("../outside") is None
    assert replies.path_of("../outside") is None
    with pytest.raises(ValueError, match="agent ID"):
        replies.keep("../outside", "{}")
    assert (replies.folder.parent / "outside.json").read_text(encoding="utf-8") == '{"a": 1}'
