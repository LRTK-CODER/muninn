from pathlib import Path

import pytest

from gates.fake_gh import FakeGh
from gates.fake_muninn import World, build_world


@pytest.fixture
def world(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(tmp_path, fake_gh, monkeypatch)


def bench_runs(**changes: object) -> dict[str, object]:
    runs: dict[str, object] = {
        "command": ["bench", "scan", "{app}", "--flow", "audit"],
        "apps": ["a", "b", "c"],
        "label": "probe-{app}",
        "rounds": 1,
        "parallel": 3,
    }
    runs.update(changes)
    return runs


def test_a_slot_without_a_budget_runs_alone_although_the_rule_allows_three(
    world: World,
) -> None:
    world.freeze(runs=bench_runs())
    for app in "abc":
        world.muninn.reply("bench", "scan", app, stdout="a table\n", sleep=0.5)

    world.start()

    starts = sorted(call["at"] for call in world.muninn.calls if call["arguments"][0] == "bench")
    assert len(starts) == 3
    assert starts[1] - starts[0] >= 0.45, "the second slot waited for the first to end"
    assert starts[2] - starts[1] >= 0.45, "the third slot waited for the second to end"


def test_slots_with_a_budget_still_run_at_the_same_time(world: World) -> None:
    world.freeze()
    for app in ("a", "b"):
        world.muninn.reply("run", "start", app, stdout="Run 20261127-070100-aaaa: ok\n", sleep=0.5)

    world.start()

    starts = sorted(call["at"] for call in world.muninn.calls if call["arguments"][0] == "run")
    assert len(starts) == 2
    assert starts[1] - starts[0] < 0.4, "both slots were running together"
