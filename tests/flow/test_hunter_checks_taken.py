import json
from collections.abc import Callable
from typing import Any

import pytest
from test_fenced_hunter_replies import CLAIMED, run_hunters
from test_running_audit_nodes import Env, ledger_of_run
from test_running_audit_nodes import env as running_env  # noqa: F401

from audit_fixtures import hunter_entry, hunter_reply, source_check


@pytest.fixture
def env(running_env: Env) -> Env:  # noqa: F811
    return running_env


def reply_with(
    change: Callable[[dict[str, Any]], None],
) -> Callable[[str, str], str]:
    def make(unit: str, agent: str) -> str:
        entry = hunter_entry(unit, agent_id=agent)
        change(entry)
        return json.dumps(hunter_reply([entry]))

    return make


def claimed_unit(env: Env) -> dict[str, Any]:
    run = env.store.list_runs()[-1]
    [unit] = [unit for unit in ledger_of_run(env, run).values() if unit["agent_id"] == CLAIMED]
    return unit


def kept_reply(env: Env) -> dict[str, Any]:
    run = env.store.list_runs()[-1]
    kept = env.store.node_bookkeeping(run.id, "audit") / "replies" / f"{CLAIMED}.json"
    reply: dict[str, Any] = json.loads(kept.read_text(encoding="utf-8"))
    return reply


def check_of(agent: str, paths: list[str], **changes: Any) -> dict[str, Any]:
    return {**source_check(agent), "reviewed_paths": paths, **changes}


def test_a_unit_path_that_no_check_owns_is_left_out_and_nothing_is_sent_back(env: Env) -> None:
    def add_a_path(entry: dict[str, Any]) -> None:
        entry["reviewed_paths"] = ["src/router.ts", "src/ghost.ts"]

    hunters, outcome = run_hunters(env, reply_with(add_a_path))

    assert hunters.count[CLAIMED] == 1, "the hunter got a second message"
    assert outcome == "covered:0"
    assert claimed_unit(env)["reviewed_paths"] == ["src/router.ts"]


def test_an_owned_path_missing_from_the_unit_list_is_added_and_nothing_is_sent_back(
    env: Env,
) -> None:
    def leave_a_path_out(entry: dict[str, Any]) -> None:
        entry["reviewed_paths"] = ["src/router.ts"]
        entry["checks"] = [check_of(CLAIMED, ["src/router.ts", "src/authz.ts"])]

    hunters, outcome = run_hunters(env, reply_with(leave_a_path_out))

    assert hunters.count[CLAIMED] == 1
    assert outcome == "covered:0"
    assert claimed_unit(env)["reviewed_paths"] == ["src/router.ts", "src/authz.ts"]


def test_the_unit_paths_are_the_union_of_its_checks_in_order_of_first_appearance(env: Env) -> None:
    def two_checks(entry: dict[str, Any]) -> None:
        entry["reviewed_paths"] = ["src/c.ts", "src/a.ts", "src/ghost.ts"]
        entry["checks"] = [
            check_of(CLAIMED, ["src/a.ts", "src/b.ts"]),
            check_of(CLAIMED, ["src/b.ts", "src/c.ts"]),
        ]

    hunters, outcome = run_hunters(env, reply_with(two_checks))

    assert hunters.count[CLAIMED] == 1
    assert outcome == "covered:0"
    assert claimed_unit(env)["reviewed_paths"] == ["src/a.ts", "src/b.ts", "src/c.ts"]


def test_a_source_check_with_no_artifact_gets_artifact_null_and_nothing_is_sent_back(
    env: Env,
) -> None:
    def drop_the_artifact(entry: dict[str, Any]) -> None:
        del entry["checks"][0]["artifact"]

    hunters, outcome = run_hunters(env, reply_with(drop_the_artifact))

    assert hunters.count[CLAIMED] == 1
    assert outcome == "covered:0"
    [check] = claimed_unit(env)["local_checks"]
    assert "artifact" in check
    assert check["artifact"] is None


def test_a_long_check_result_is_cut_to_200_characters_in_the_ledger_and_whole_in_the_kept_reply(
    env: Env,
) -> None:
    long = "The owner check applies before the update. " * 30

    def long_result(entry: dict[str, Any]) -> None:
        entry["checks"][0]["result"] = long

    hunters, outcome = run_hunters(env, reply_with(long_result))

    assert hunters.count[CLAIMED] == 1
    assert outcome == "covered:0"
    [check] = claimed_unit(env)["local_checks"]
    assert check["result"] == long[:199].strip() + "…"
    assert len(long) > 1000
    assert kept_reply(env)["units"][0]["checks"][0]["result"] == long


def test_a_check_result_of_200_characters_or_fewer_is_kept_as_it_is(env: Env) -> None:
    short = "x" * 200

    def exact(entry: dict[str, Any]) -> None:
        entry["checks"][0]["result"] = short

    run_hunters(env, reply_with(exact))

    [check] = claimed_unit(env)["local_checks"]
    assert check["result"] == short


def test_the_cut_counts_utf_16_units_and_does_not_split_a_character(env: Env) -> None:
    emoji = "\U0001f600"

    def emoji_result(entry: dict[str, Any]) -> None:
        entry["checks"][0]["result"] = emoji * 150

    run_hunters(env, reply_with(emoji_result))

    [check] = claimed_unit(env)["local_checks"]
    assert check["result"] == emoji * 99 + "…"


def test_the_other_fields_of_a_check_are_kept_as_the_hunter_wrote_them(env: Env) -> None:
    def long_result(entry: dict[str, Any]) -> None:
        entry["checks"][0]["result"] = "y" * 900

    run_hunters(env, reply_with(long_result))

    [check] = claimed_unit(env)["local_checks"]
    sent = source_check(CLAIMED)
    for name in ("agent_id", "reviewed_paths", "invariant", "method", "artifact"):
        assert check[name] == sent[name], name


def test_a_check_with_method_local_still_goes_back(env: Env) -> None:
    def local(entry: dict[str, Any]) -> None:
        entry["checks"][0]["method"] = "local"
        entry["checks"][0]["artifact"] = f"agents/{CLAIMED}/artifacts/check.txt"

    hunters, outcome = run_hunters(env, reply_with(local))

    assert hunters.count[CLAIMED] == 2
    assert outcome == "covered:1"


def test_a_byte_order_mark_at_the_cut_is_dropped_and_nothing_is_sent_back(env: Env) -> None:
    def mark_at_the_cut(entry: dict[str, Any]) -> None:
        entry["checks"][0]["result"] = "a" * 198 + "\ufeff" + "b" * 100

    hunters, outcome = run_hunters(env, reply_with(mark_at_the_cut))

    assert hunters.count[CLAIMED] == 1
    assert outcome == "covered:0"
    [check] = claimed_unit(env)["local_checks"]
    assert check["result"] == "a" * 198 + "…"


def test_a_result_that_is_not_unicode_text_past_the_cut_still_goes_back(env: Env) -> None:
    def lone_surrogate(entry: dict[str, Any]) -> None:
        entry["checks"][0]["result"] = "a" * 300 + "\ud800"

    hunters, _ = run_hunters(env, reply_with(lone_surrogate))

    assert hunters.count[CLAIMED] == 2


def test_a_long_result_with_nothing_visible_still_goes_back(env: Env) -> None:
    def blank(entry: dict[str, Any]) -> None:
        entry["checks"][0]["result"] = " " * 300

    hunters, _ = run_hunters(env, reply_with(blank))

    assert hunters.count[CLAIMED] == 2
