import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from gates.fake_gh import FakeGh
from gates.fake_muninn import World, build_world


@pytest.fixture
def world(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(tmp_path, fake_gh, monkeypatch)


def wait_until(condition: Callable[[], bool], what: str) -> None:
    deadline = time.time() + 15
    while not condition() and time.time() < deadline:
        time.sleep(0.05)
    assert condition(), f"waited for {what}"


def round_command(world: World, *arguments: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-m", "devgates.round", *arguments],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def test_two_starts_never_run_a_slot_twice_even_when_one_waits_before_it_takes_the_lock(
    world: World,
) -> None:
    world.freeze()
    world.muninn.slow_first_spend_status(3.0)
    first = round_command(world, "start", "probe-314", "--checkout", str(world.checkout))
    try:
        wait_until(lambda: bool(world.muninn.started("spend")), "the first start to be underway")

        world.start()
    finally:
        first.wait()

    assert len(world.muninn.started("run", "start")) == 2, "each slot ran exactly once"
    assert [slot["state"] for slot in world.manifest()["slots"]] == ["done", "done"]


def test_two_reads_never_decide_twice(world: World) -> None:
    world.freeze()
    assert world.start() == 0
    world.slow_reader(3.0)
    first = round_command(world, "read", "probe-314")
    try:
        wait_until(
            lambda: bool((world.uv.directory / "uv-calls.jsonl").read_text().strip()),
            "the first read to run the reader",
        )

        assert world.read() != 0, "a read while another read decides is refused"
    finally:
        first.wait()

    calls = (world.uv.directory / "uv-calls.jsonl").read_text().splitlines()
    assert len(calls) == 1, "the reader ran once"
    assert (world.round_directory / "verdict.json").is_file(), "the first read stored its verdict"


def test_the_lock_is_gone_when_a_command_has_ended(world: World) -> None:
    world.freeze()
    assert world.start() == 0
    assert world.read() == 0

    assert not (world.round_directory / "start.lock").exists()


def test_a_lock_whose_process_is_gone_does_not_block_a_start(world: World) -> None:
    world.freeze()
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    (world.round_directory / "start.lock").write_text(str(gone.pid))

    assert world.start() == 0
