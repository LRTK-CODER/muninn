from pathlib import Path

import pytest

from devgates.round_verdict import parse_reader_output
from gates.fake_gh import FakeGh
from gates.fake_muninn import World, build_world

BAD = [
    '{"metrics": {"a": NaN}, "per_app": {}, "runs": []}',
    '{"metrics": {"a": Infinity}, "per_app": {}, "runs": []}',
    '{"metrics": {"a": -Infinity}, "per_app": {}, "runs": []}',
    '{"metrics": {"a": 1e999}, "per_app": {}, "runs": []}',
    '{"metrics": {"a": 1}, "per_app": {"x": {"b": NaN}}, "runs": []}',
    '{"metrics": {"a": 1}, "per_app": {"x": {"b": -1e999}}, "runs": []}',
    '{"metrics": {"a": 1' + "0" * 400 + '}, "per_app": {}, "runs": []}',
]


@pytest.fixture
def world(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(tmp_path, fake_gh, monkeypatch)


@pytest.mark.parametrize("line", BAD)
def test_a_number_that_is_not_finite_is_not_a_valid_output(line: str) -> None:
    parsed = parse_reader_output("a table\n" + line + "\n")

    assert isinstance(parsed, str)
    assert "finite" in parsed


def test_finite_numbers_are_still_read() -> None:
    parsed = parse_reader_output(
        '{"metrics": {"a": 1e300}, "per_app": {"x": {"b": -2}}, "runs": []}'
    )

    assert not isinstance(parsed, str)


def test_a_reader_that_prints_nan_reads_as_none(world: World) -> None:
    world.freeze()
    assert world.start() == 0
    (world.reader.parent / "reader-output.json").write_text(
        '{"metrics": {"paired_f3_delta": NaN}, "per_app": '
        '{"a": {"f3_delta": 0.1}, "b": {"f3_delta": 0.2}}, "runs": ["20261127-070100-aaaa", '
        '"20261127-070200-bbbb"]}'
    )

    assert world.read() == 0

    verdict = world.verdict()
    assert verdict["result"] == "none"
    assert any("finite" in reason for reason in verdict["reasons"])
