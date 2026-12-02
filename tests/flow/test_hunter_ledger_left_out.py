import json
from collections.abc import Sequence

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from test_hunt_units import (
    FIVE_IDS,
    FIVE_REFS,
    HUNT,
    agent_of,
    covers,
    five_units,
    flow,
    hunt,
    unit_of,
)
from test_running_audit_nodes import (
    Env,
    calls,
    ledger_of_run,
    spawn,
    stops_open,
    tool_reply,
)
from test_running_audit_nodes import env as running_env  # noqa: F401

from audit_fixtures import hunter_entry, hunter_reply, needs_node
from fakes import text
from muninn.core.models import RunStatus

LEDGER = "/output/coverage-ledger.json"
SPELLINGS = [
    LEDGER,
    "/output//coverage-ledger.json",
    "/output/./coverage-ledger.json",
    "/output/notes/../coverage-ledger.json",
]


@pytest.fixture
def env(running_env: Env) -> Env:  # noqa: F811
    return running_env


def two_units_reply(messages: Sequence[BaseMessage]) -> AIMessage:
    entries = [hunter_entry(coverage_id, agent_id="hunter-1") for coverage_id in FIVE_IDS[:2]]
    return text(json.dumps(hunter_reply(entries)))


def first_message(env: Env, role: str) -> str:
    requests = env.requests(role)
    assert requests, role
    return str(requests[0].messages[1].text)


def assert_only_the_ledger_text_of_other_units_is_gone(message: str, mine: Sequence[str]) -> None:
    for coverage_id in FIVE_IDS:
        assert (coverage_id in message) == (coverage_id in mine), coverage_id


@needs_node
@pytest.mark.parametrize("attachment", [{}, {"start_line": 1, "end_line": 40}])
@pytest.mark.parametrize("path", SPELLINGS)
def test_a_hunter_given_units_by_spawn_subagent_is_not_sent_the_ledger_but_its_units(
    env: Env, path: str, attachment: dict[str, int]
) -> None:
    env.script.sub = two_units_reply
    env.script.main = [
        five_units,
        lambda messages: calls(
            spawn(
                "HUNT u1 and u2",
                role="general",
                agent_id="hunter-1",
                units=["u1", "u2"],
                attachments=[{"path": path, **attachment}, {"path": "/target/app.py"}],
            )
        ),
        stops_open,
    ]

    run = env.engine().start(env.project, env.flow(4, bookkeeping="muninn"))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    message = first_message(env, "general")
    assert_only_the_ledger_text_of_other_units_is_gone(message, FIVE_IDS[:2])
    assert "<attached path=" in message
    assert "coverage-ledger.json" not in message.split("muninn adds")[0]
    assert "SELECT 1" in message
    assert message.startswith("HUNT u1 and u2")
    for handle, coverage_id in zip(("u1", "u2"), FIVE_IDS[:2], strict=True):
        assert f"unit {handle} of the coverage ledger" in message, handle
        assert f'"coverage_id": "{coverage_id}"' in message, handle
    assert message.index("SELECT 1") < message.index("unit u1 of the coverage ledger")
    assert message.index("unit u1 of the coverage ledger") < message.index(
        "unit u2 of the coverage ledger"
    )
    assert FIVE_REFS[2]["surface"] not in message
    reply = tool_reply(env, 2)
    assert "coverage-ledger.json" in reply.splitlines()[0]
    assert "left out" in reply.splitlines()[0]
    assert reply.startswith("muninn: ")
    ledger = ledger_of_run(env, run)
    assert [ledger[coverage_id]["status"] for coverage_id in FIVE_IDS[:2]] == ["covered"] * 2


@needs_node
def test_a_hunter_that_hunt_units_starts_is_not_sent_the_ledger_and_the_reply_has_the_note(
    env: Env,
) -> None:
    env.script.sub = covers
    env.script.main = [
        five_units,
        hunt(attachments=[{"path": LEDGER}, {"path": "/target/app.py"}]),
        stops_open,
    ]

    run = env.engine().start(env.project, flow(env, 4))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    requests = env.requests("general")
    assert len(requests) == 5
    for request in requests:
        message = request.messages[1].text
        mine = unit_of(request.messages)
        assert_only_the_ledger_text_of_other_units_is_gone(message, [mine])
        assert message.startswith(HUNT)
        assert message.count("SELECT 1") == 1
        assert agent_of(request.messages) in message
        assert f'"coverage_id": "{mine}"' in message
    reply = tool_reply(env, 2)
    notes = [line for line in reply.splitlines() if line.startswith("muninn: ")]
    assert len(notes) == 1, reply
    assert "coverage-ledger.json" in notes[0]
    assert "left out" in notes[0]


@needs_node
def test_a_sub_agent_given_no_units_is_still_sent_the_ledger_it_is_attached(env: Env) -> None:
    env.script.main = [
        five_units,
        lambda messages: calls(
            spawn("CRITIC read the ledger", role="research", attachments=[{"path": LEDGER}])
        ),
        stops_open,
    ]
    env.script.sub = lambda messages: text("done")

    run = env.engine().start(env.project, env.flow(4, bookkeeping="muninn"))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    message = first_message(env, "research")
    for coverage_id in FIVE_IDS:
        assert coverage_id in message, coverage_id
    assert "<attached path=" in message
    assert "left out" not in tool_reply(env, 2)
