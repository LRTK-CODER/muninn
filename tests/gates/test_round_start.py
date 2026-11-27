import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from devgates.round_model import SlotState
from devgates.round_start import over_ceiling, run_ids_in
from gates.fake_gh import FakeGh
from gates.fake_muninn import APP_RUNS, USAGE, World, build_world


@pytest.fixture
def world(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(tmp_path, fake_gh, monkeypatch)


def refusal(world: World, capsys: pytest.CaptureFixture[str]) -> str:
    assert world.start() == 2
    assert world.muninn.started("run") == [], "a refused start must not run anything"
    return capsys.readouterr().err


def test_a_round_that_was_never_frozen_is_refused(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    said = refusal(world, capsys)

    assert "No round named 'probe-314' is frozen" in said
    assert "devgates.round freeze" in said


def test_a_comment_edited_after_the_freeze_is_refused(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()
    world.comment_says(world.rule_path.read_text(), updated_at="2026-11-27T06:30:00Z")

    assert "was edited after the freeze" in refusal(world, capsys)


def test_a_comment_with_another_body_is_refused(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()
    world.comment_says(world.rule_path.read_text() + "\nA line added later.\n")

    assert "is not the frozen text" in refusal(world, capsys)


def test_a_reader_that_changed_after_the_freeze_is_refused(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()
    world.reader.write_text(world.reader.read_text() + "\n# a line added later\n")

    assert f"The file {world.reader} named by the rule changed" in refusal(world, capsys)


def test_a_round_with_a_verdict_is_refused(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()
    assert world.start() == 0
    assert world.read() == 0
    calls = len(world.muninn.started("run"))

    assert world.start() == 2
    assert "has a verdict already" in capsys.readouterr().err
    assert len(world.muninn.started("run")) == calls


def test_a_checkout_whose_muninn_has_no_spending_cap_is_refused(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()
    world.muninn.spend_status_fails()

    said = refusal(world, capsys)

    assert "cannot report its spending cap" in said
    assert "spend status --json" in said


def test_a_flow_billed_to_an_api_without_a_cap_is_refused(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    command = ["run", "start", "{app}", "--flow", "flows/api.yaml", "--budget", "1"]
    world.freeze(runs={**world.rule_data()["runs"], "command": command})
    world.muninn.set_cap("openai", None)

    said = refusal(world, capsys)

    assert "billed to the openai API" in said
    assert "muninn spend cap openai" in said


def test_a_flow_billed_to_an_api_whose_provider_is_not_listed_is_refused(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    command = ["run", "start", "{app}", "--flow", "flows/api.yaml", "--budget", "1"]
    world.freeze(runs={**world.rule_data()["runs"], "command": command})
    world.muninn.drop_provider("openai")

    assert "billed to the openai API" in refusal(world, capsys)


def test_every_slot_runs_once_in_the_checkout_with_its_output_saved(world: World) -> None:
    world.freeze()

    assert world.start() == 0

    assert sorted(world.muninn.started("run", "start")) == [
        ["run", "start", "a", "--flow", "audit", "--budget", "1"],
        ["run", "start", "b", "--flow", "audit", "--budget", "1"],
    ]
    cwds = {call["cwd"] for call in world.muninn.calls if call["arguments"][0] == "run"}
    assert cwds == {str(world.checkout.resolve())}
    slots = {slot["id"]: slot for slot in world.manifest()["slots"]}
    assert slots["r1-a"]["state"] == "done"
    assert slots["r1-a"]["run_ids"] == [APP_RUNS["a"]]
    assert "Run " + APP_RUNS["a"] in (world.round_directory / slots["r1-a"]["stdout"]).read_text()
    assert (world.round_directory / "ended.txt").is_file()


def test_slots_run_at_most_parallel_at_a_time(world: World) -> None:
    world.freeze(runs={**world.rule_data()["runs"], "rounds": 2, "parallel": 2})
    for app in APP_RUNS:
        world.muninn.reply(
            "run", "start", app, stdout=f"Run {APP_RUNS[app]}: succeeded\n", sleep=0.4
        )

    world.start()

    starts = sorted(call["at"] for call in world.muninn.calls if call["arguments"][0] == "run")
    assert len(starts) == 4
    assert starts[2] - starts[0] >= 0.35, "the third slot waited for one of the first two"


def test_the_budgets_of_the_running_slots_count_against_the_ceiling(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = {**world.rule_data()["runs"], "rounds": 3, "parallel": 3, "apps": ["a", "b"]}
    world.freeze(runs=runs, ceiling_usd=2.5)
    for app in APP_RUNS:
        world.muninn.reply(
            "run", "start", app, stdout=f"Run {APP_RUNS[app]}: succeeded\n", sleep=0.5
        )

    code = world.start()

    assert code == 3
    started = world.muninn.started("run", "start")
    assert len(started) == 2, "two budgets of $1 are promised, and a third would pass $2.50"
    said = capsys.readouterr().out
    assert "could pass the ceiling of $2.50" in said
    assert "$2.00 promised to the slots now running" in said
    states = [slot["state"] for slot in world.manifest()["slots"]]
    assert states.count("pending") == 4


def test_what_the_runs_of_the_round_spent_counts_against_the_ceiling(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = {**world.rule_data()["runs"], "parallel": 1, "rounds": 2}
    world.freeze(runs=runs, ceiling_usd=3.3)
    world.muninn.set_run_cost(APP_RUNS["a"], 2.0)
    world.muninn.set_run_cost(APP_RUNS["b"], 0.4)

    code = world.start()

    assert code == 3
    assert len(world.muninn.started("run", "start")) == 2
    assert world.muninn.started(
        "spend", "status", "--json", "--run", APP_RUNS["a"], "--run", APP_RUNS["b"]
    )
    assert "$2.40 spent" in capsys.readouterr().out


def test_a_slot_without_a_budget_waits_only_for_the_ceiling_to_be_reached() -> None:
    assert over_ceiling(5.0, 4.9, 0.0, None) is None
    assert over_ceiling(5.0, 5.0, 0.0, None) is not None
    assert over_ceiling(5.0, 3.0, 2.0, None) is not None
    assert over_ceiling(5.0, 3.0, 1.0, 1.0) is None
    assert over_ceiling(5.0, 3.0, 1.0, 1.5) is not None


def test_a_slot_that_exited_with_1_or_130_is_done_and_is_not_run_again(world: World) -> None:
    world.freeze()
    world.muninn.reply("run", "start", "a", stdout=f"Run {APP_RUNS['a']}: failed\n", exit_code=1)
    world.muninn.reply("run", "start", "b", stdout=f"Run {APP_RUNS['b']}: stopped\n", exit_code=130)
    assert world.start() == 0
    assert [slot["exit_code"] for slot in world.manifest()["slots"]] == [1, 130]
    first = len(world.muninn.started("run", "start"))

    assert world.start() == 0

    assert len(world.muninn.started("run", "start")) == first, "a done slot is never run again"
    assert [slot["state"] for slot in world.manifest()["slots"]] == ["done", "done"]


def test_starting_again_runs_only_the_slots_that_are_still_pending(world: World) -> None:
    runs = {**world.rule_data()["runs"], "parallel": 1}
    world.freeze(runs=runs, ceiling_usd=1.5)
    world.muninn.set_run_cost(APP_RUNS["a"], 1.0)
    assert world.start() == 3
    assert [slot["state"] for slot in world.manifest()["slots"]] == ["done", "pending"]
    world.muninn.set_run_cost(APP_RUNS["a"], 0.1)

    assert world.start() == 0

    assert world.muninn.started("run", "start") == [
        ["run", "start", "a", "--flow", "audit", "--budget", "1"],
        ["run", "start", "b", "--flow", "audit", "--budget", "1"],
    ]


def test_a_running_slot_whose_process_is_gone_becomes_lost_and_is_not_run(world: World) -> None:
    world.freeze()
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    manifest = world.manifest()
    manifest["slots"][0].update(state="running", pid=gone.pid, started_at="2026-11-27T06:10:00Z")
    (world.round_directory / "manifest.json").write_text(json.dumps(manifest))

    assert world.start() == 0

    slots = {slot["id"]: slot for slot in world.manifest()["slots"]}
    assert slots["r1-a"]["state"] == SlotState.LOST
    assert slots["r1-b"]["state"] == SlotState.DONE
    assert world.muninn.started("run", "start") == [
        ["run", "start", "b", "--flow", "audit", "--budget", "1"]
    ]


def test_a_running_slot_whose_process_is_alive_blocks_the_start(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()
    alive = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        manifest = world.manifest()
        manifest["slots"][0].update(state="running", pid=alive.pid)
        (world.round_directory / "manifest.json").write_text(json.dumps(manifest))

        assert world.start() == 2
        assert "is still running as process" in capsys.readouterr().err
    finally:
        alive.kill()
        alive.wait()


def test_a_flow_on_the_codex_login_is_held_back_when_the_week_is_over_70_percent(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()
    world.muninn.reply("auth", "status", stdout=USAGE.format(percent=73))

    assert world.start() == 3

    assert world.muninn.started("run", "start") == []
    assert "Codex 7-day usage is 73%" in capsys.readouterr().out


def test_a_flow_on_an_api_does_not_ask_for_the_codex_usage(world: World) -> None:
    command = ["run", "start", "{app}", "--flow", "flows/api.yaml", "--budget", "1"]
    world.freeze(runs={**world.rule_data()["runs"], "command": command})
    world.muninn.reply("auth", "status", stdout=USAGE.format(percent=99))
    for app in APP_RUNS:
        world.muninn.reply("run", "start", app, stdout=f"Run {APP_RUNS[app]}: succeeded\n")

    assert world.start() == 0
    assert world.muninn.started("auth") == []


def test_the_runs_of_a_bench_slot_are_the_stored_runs_with_its_label_that_started_meanwhile(
    world: World,
) -> None:
    runs = {
        "command": ["bench", "scan", "{app}", "--flow", "audit"],
        "apps": ["a"],
        "label": "probe-{round}",
        "rounds": 1,
    }
    world.freeze(runs=runs, ceiling_usd=5)
    world.muninn.reply("bench", "scan", "a", stdout="a table without any run id\n", sleep=0.3)
    world.lookup.noted["probe-1"] = [("20261127-070500-cccc", 0.1)]
    world.lookup.noted["probe-other"] = [("20261127-070600-dddd", 0.1)]

    assert world.start() == 0

    slot = world.manifest()["slots"][0]
    assert slot["arguments"] == ["bench", "scan", "a", "--flow", "audit", "--label", "probe-1"]
    assert slot["run_ids"] == ["20261127-070500-cccc"]


def test_run_ids_are_read_from_the_run_lines_of_both_outputs() -> None:
    out = "table\nRun 20261127-051219-0350: succeeded\nProject p, flow audit\n"
    err = "New run 20261127-051300-abcd: update\nRun 20261127-051219-0350: stopped\n"

    assert run_ids_in(out, err) == ("20261127-051219-0350", "20261127-051300-abcd")


def test_a_second_start_while_the_first_runs_is_refused(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()
    for app in APP_RUNS:
        world.muninn.reply("run", "start", app, stdout=f"Run {APP_RUNS[app]}: ok\n", sleep=1.0)
    first = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "devgates.round",
            "start",
            "probe-314",
            "--checkout",
            str(world.checkout),
        ]
    )
    try:
        deadline = time.time() + 10
        while not (world.round_directory / "start.lock").exists() and time.time() < deadline:
            time.sleep(0.05)

        assert world.start() == 2
        assert "is being started by process" in capsys.readouterr().err
    finally:
        first.wait()


def test_started_slots_have_times_in_utc(world: World) -> None:
    world.freeze()
    world.start()

    slot = world.manifest()["slots"][0]
    assert datetime.fromisoformat(slot["started_at"]).tzinfo == UTC
