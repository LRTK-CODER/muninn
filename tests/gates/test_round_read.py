import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from devgates.round_start import StoreLookup
from gates.fake_gh import FakeGh
from gates.fake_muninn import APP_RUNS, World, build_world


@pytest.fixture
def world(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(tmp_path, fake_gh, monkeypatch)


def finished_round(world: World, **changes: object) -> None:
    world.freeze(**changes)
    assert world.start() == 0


def reasons(world: World) -> list[str]:
    assert world.read() == 0
    return list(world.verdict()["reasons"])


def test_a_round_that_holds_its_pass_lines_reads_as_a_pass(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    finished_round(world)

    assert world.read() == 0

    assert world.verdict()["result"] == "pass"
    assert "Verdict: pass" in capsys.readouterr().out
    assert "table of the reader" in (world.round_directory / "read.txt").read_text()


def test_the_reader_runs_through_uv_with_the_manifest(world: World) -> None:
    finished_round(world)
    world.read()

    calls = [
        json.loads(line)
        for line in (world.uv.directory / "uv-calls.jsonl").read_text().splitlines()
    ]
    assert calls[-1]["arguments"] == [
        "run",
        "python",
        str(world.reader),
        str(world.round_directory / "manifest.json"),
    ]


def test_a_value_below_the_fail_line_reads_as_a_fail(world: World) -> None:
    finished_round(world)
    world.set_reader_output(metrics={"paired_f3_delta": -0.2})

    world.read()

    assert world.verdict()["result"] == "fail"


def test_a_metric_equal_to_its_line_reads_as_none(world: World) -> None:
    finished_round(world)
    world.set_reader_output(metrics={"paired_f3_delta": 0.05})

    world.read()

    assert world.verdict()["result"] == "none"


def test_a_comment_edited_after_the_runs_reads_as_none(world: World) -> None:
    finished_round(world)
    world.comment_says(
        world.rule_path.read_text() + "\nChanged.\n", updated_at="2026-11-27T08:00:00Z"
    )

    found = reasons(world)

    assert world.verdict()["result"] == "none"
    assert any("edited after the freeze" in reason for reason in found)


def test_a_reader_changed_after_the_freeze_reads_as_none_without_running_it(world: World) -> None:
    finished_round(world)
    world.reader.write_text(world.reader.read_text() + "\n# changed\n")

    found = reasons(world)

    assert world.verdict()["result"] == "none"
    assert any("changed after the freeze" in reason for reason in found)
    assert not (world.uv.directory / "uv-calls.jsonl").read_text()


def test_a_pending_slot_reads_as_none_and_the_round_can_still_go_on(world: World) -> None:
    world.freeze()

    assert world.read() == 3

    assert not (world.round_directory / "verdict.json").exists()
    assert world.start() == 0
    assert world.read() == 0
    assert world.verdict()["result"] == "pass"


def test_a_pending_slot_is_named_in_the_none(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()

    world.read()

    printed = capsys.readouterr().out
    assert "Verdict: none" in printed
    assert "Slot r1-a is not finished" in printed


def test_a_rule_without_a_pass_line_reads_as_none(world: World) -> None:
    finished_round(world, **{"pass": [], "fail": []})
    world.set_reader_output(metrics={"paired_f3_delta": 9.0})

    found = reasons(world)

    assert world.verdict()["result"] == "none"
    assert any("no pass line" in reason for reason in found)


def test_a_run_the_reader_used_that_is_not_of_the_round_reads_as_none(world: World) -> None:
    finished_round(world)
    world.set_reader_output(runs=[*APP_RUNS.values(), "20261127-050000-eeee"])

    found = reasons(world)

    assert world.verdict()["result"] == "none"
    assert any("20261127-050000-eeee" in reason for reason in found)


def test_a_run_of_the_baseline_file_may_be_used_by_the_reader(world: World) -> None:
    finished_round(world)
    world.set_reader_output(runs=[*APP_RUNS.values(), "20261126-000000-bbbb"])

    world.read()

    assert world.verdict()["result"] == "pass"


def test_a_run_of_the_round_that_started_before_the_freeze_reads_as_none(world: World) -> None:
    finished_round(world)
    world.lookup.starts[APP_RUNS["a"]] = datetime(2026, 11, 27, 5, 59, tzinfo=UTC)

    found = reasons(world)

    assert world.verdict()["result"] == "none"
    assert any("not later than the freeze" in reason for reason in found)


def test_a_run_that_started_at_the_moment_of_the_freeze_reads_as_none(world: World) -> None:
    finished_round(world)
    world.lookup.starts[APP_RUNS["b"]] = datetime(2026, 11, 27, 6, 0, tzinfo=UTC)

    reasons(world)

    assert world.verdict()["result"] == "none"


def test_a_metric_the_reader_did_not_print_reads_as_none(world: World) -> None:
    finished_round(world)
    world.set_reader_output(metrics={"another": 1.0})

    found = reasons(world)

    assert world.verdict()["result"] == "none"
    assert any("'paired_f3_delta'" in reason for reason in found)


def test_an_app_missing_from_per_app_while_floors_are_set_reads_as_none(world: World) -> None:
    finished_round(world)
    world.set_reader_output(per_app={"a": {"f3_delta": 0.1}})

    found = reasons(world)

    assert world.verdict()["result"] == "none"
    assert any("'b' is missing from per_app" in reason for reason in found)


def test_a_reader_that_fails_reads_as_none(world: World) -> None:
    finished_round(world)
    (world.reader.parent / "reader-exit").write_text("3")

    found = reasons(world)

    assert world.verdict()["result"] == "none"
    assert any("reader failed with exit code 3" in reason for reason in found)


def test_a_last_line_that_is_not_the_json_object_reads_as_none(world: World) -> None:
    finished_round(world)
    (world.reader.parent / "reader-output.json").write_text("the numbers are fine, trust me")

    found = reasons(world)

    assert world.verdict()["result"] == "none"
    assert any("not a JSON object" in reason for reason in found)


def test_a_lost_slot_reads_as_none(world: World) -> None:
    world.freeze()
    manifest = world.manifest()
    manifest["slots"][0].update(state="lost")
    (world.round_directory / "manifest.json").write_text(json.dumps(manifest))
    assert world.start() == 0

    found = reasons(world)

    assert world.verdict()["result"] == "none"
    assert any("r1-a was lost" in reason for reason in found)


def test_a_second_read_prints_the_stored_verdict_even_when_the_reader_would_now_differ(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    finished_round(world)
    world.read()
    first = (world.round_directory / "verdict.json").read_text()
    capsys.readouterr()
    world.set_reader_output(metrics={"paired_f3_delta": -0.4})
    reader_calls = (world.uv.directory / "uv-calls.jsonl").read_text()

    assert world.read() == 0

    assert "Verdict: pass" in capsys.readouterr().out
    assert (world.round_directory / "verdict.json").read_text() == first
    assert (world.uv.directory / "uv-calls.jsonl").read_text() == reader_calls


def test_the_store_lookup_reads_runs_from_the_run_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from muninn.adapters.run_store import LocalRunStore
    from muninn.core.models import Project, Run, RunStatus

    monkeypatch.setenv("MUNINN_HOME", str(tmp_path / "muninn-home"))
    store = LocalRunStore(tmp_path / "muninn-home")
    began = datetime(2026, 11, 27, 7, 0, tzinfo=UTC)
    store.add_project(Project("p", "/x", "snap", began))
    store.create_run(
        Run(
            id="20261127-070000-abcd",
            project="p",
            flow_name="detect",
            flow_sha256="h",
            source_snapshot="snap",
            status=RunStatus.SUCCEEDED,
            started_at=began,
            note="probe-1",
        )
    )

    lookup = StoreLookup()

    assert lookup.started_at("20261127-070000-abcd") == began
    assert lookup.started_at("20261127-070001-ffff") is None
    assert lookup.with_note("probe-1") == [("20261127-070000-abcd", began)]
    assert lookup.with_note("other") == []
