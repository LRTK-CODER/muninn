from pathlib import Path

import pytest

from devgates.round import main
from gates.fake_gh import FakeGh
from gates.fake_muninn import APP_RUNS, RESULT_URL, World, build_world


@pytest.fixture
def world(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(tmp_path, fake_gh, monkeypatch)


def refusal(world: World, capsys: pytest.CaptureFixture[str]) -> str:
    assert world.start() == 2
    assert world.muninn.started("run") == [], "a refused start must not run anything"
    return capsys.readouterr().err


def refusal_after(world: World, capsys: pytest.CaptureFixture[str], calls: int) -> str:
    capsys.readouterr()
    assert world.start() == 2
    assert len(world.muninn.started("run", "start")) == calls, "a refused start runs nothing"
    return capsys.readouterr().err


def test_a_checkout_with_an_untracked_file_is_refused(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()
    (world.checkout / "stray.txt").write_text("not committed\n")

    assert "uncommitted changes" in refusal(world, capsys)


def test_a_checkout_with_an_edited_file_is_refused(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.freeze()
    (world.checkout / "flows" / "api.yaml").write_text("name: edited\n")

    assert "uncommitted changes" in refusal(world, capsys)


def test_the_first_start_stores_the_commit_of_the_checkout(world: World) -> None:
    world.freeze()

    assert world.start() == 0

    assert world.manifest()["commit"] == world.head()


def test_a_start_from_another_commit_is_refused_and_names_both_commits(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = {**world.rule_data()["runs"], "parallel": 1}
    world.freeze(runs=runs, ceiling_usd=1.5)
    world.muninn.set_run_cost(APP_RUNS["a"], 1.0)
    measured = world.head()
    assert world.start() == 3
    calls = len(world.muninn.started("run", "start"))
    (world.checkout / "flows" / "api.yaml").write_text("name: changed after the first start\n")
    changed = world.commit_all("change the code that was measured")

    said = refusal_after(world, capsys, calls)

    assert measured in said
    assert changed in said
    assert world.manifest()["commit"] == measured


def test_a_start_again_from_the_same_commit_goes_on(world: World) -> None:
    runs = {**world.rule_data()["runs"], "parallel": 1}
    world.freeze(runs=runs, ceiling_usd=1.5)
    world.muninn.set_run_cost(APP_RUNS["a"], 1.0)
    assert world.start() == 3
    world.muninn.set_run_cost(APP_RUNS["a"], 0.1)

    assert world.start() == 0


def test_status_shows_the_measured_commit(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.freeze()
    world.start()
    capsys.readouterr()

    assert main(["status", "probe-314"]) == 0

    assert f"Measured commit: {world.head()}" in capsys.readouterr().out


def test_the_result_comment_shows_the_measured_commit(world: World, fake_gh: FakeGh) -> None:
    world.freeze()
    world.start()
    world.read()
    world.gh_posts(RESULT_URL)
    world.comment_says("the result", comment_id=888)

    assert main(["post", "probe-314"]) == 0

    posts = [call for call in fake_gh.calls if call[:2] == ["issue", "comment"]]
    assert f"Measured commit: {world.head()}" in Path(posts[1][4]).read_text()
