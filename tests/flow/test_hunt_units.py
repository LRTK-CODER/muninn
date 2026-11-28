import functools
import itertools
import json
import re
import threading
import time
from collections.abc import Sequence
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from test_hunting_time import Clock
from test_running_audit_nodes import (
    SCRIPTS,
    Env,
    Turn,
    calls,
    ledger_of_run,
    spawn,
    stops_open,
    tool_outputs,
    tool_reply,
)
from test_running_audit_nodes import env as running_env  # noqa: F401

from audit_fixtures import UNIT_REFS, hunter_entry, hunter_reply, needs_node, new_unit_arguments
from fakes import ScriptedChatModel, text
from muninn.core.errors import ModelCallError, UsageLimitError
from muninn.core.flow import Flow
from muninn.core.models import Run, RunStatus
from muninn.flow.audit import run_audit
from muninn.flow.hunters import NO_UNIT, Hunters
from muninn.flow.hunting import HUNTING_TIME_OVER
from muninn.flow.ledger_tools import MAX_REPORTED_CHARACTERS

FIFTH_REFS = {
    "surface": "src/reports.ts#GET /reports",
    "boundary": "src/authz.ts#requireAnalyst",
    "subsystem": "packages/reports",
    "attack_class": "ATTACK-CLASSES.md#Access control",
}
FIVE_REFS = [*UNIT_REFS, FIFTH_REFS]
FIVE_IDS = [SCRIPTS.coverage_id(refs) for refs in FIVE_REFS]
HUNT = "HUNT every planned unit"


@pytest.fixture
def env(running_env: Env) -> Env:  # noqa: F811
    return running_env


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    moving = Clock()
    monkeypatch.setattr("muninn.flow.runner.run_audit", functools.partial(run_audit, clock=moving))
    return moving


def flow(env: Env, max_subagents: int = 4, minutes: float | None = None) -> Flow:
    data = env.flow(max_subagents, bookkeeping="muninn").model_dump()
    data["nodes"][0]["hunters"] = "muninn"
    if minutes is not None:
        data["nodes"][0]["hunting_minutes"] = minutes
    return Flow.model_validate(data)


def start(env: Env, max_subagents: int = 4, minutes: float | None = None) -> Run:
    return env.engine().start(env.project, flow(env, max_subagents, minutes))


def five_units(messages: Sequence[BaseMessage]) -> AIMessage:
    return calls(("add_units", {"units": [new_unit_arguments(refs) for refs in FIVE_REFS]}))


def hunt(**arguments: Any) -> Turn:
    return lambda messages: calls(("hunt_units", {"prompt": HUNT, **arguments}))


def agent_of(messages: Sequence[BaseMessage]) -> str:
    found = re.search(r"your agent_id: (\S+)\.", messages[1].text)
    assert found is not None, messages[1].text
    return found.group(1)


def unit_of(messages: Sequence[BaseMessage]) -> str:
    found = re.search(r"holds the coverage_id (\S+) once", messages[1].text)
    assert found is not None, messages[1].text
    return found.group(1).removesuffix(".")


def covers(messages: Sequence[BaseMessage]) -> AIMessage:
    agent = agent_of(messages)
    return text(hunter_reply_for(unit_of(messages), agent))


def hunter_reply_for(coverage_id: str, agent: str) -> str:
    return json.dumps(hunter_reply([hunter_entry(coverage_id, agent_id=agent)]))


def hunter_texts(env: Env) -> dict[str, str]:
    return {
        agent_of(request.messages): request.messages[1].text for request in env.requests("general")
    }


def owners(env: Env, run: Run) -> dict[str, str | None]:
    return {coverage_id: unit["agent_id"] for coverage_id, unit in ledger_of_run(env, run).items()}


def statuses(env: Env, run: Run) -> list[str]:
    return [unit["status"] for unit in ledger_of_run(env, run).values()]


@needs_node
def test_with_hunters_muninn_the_main_agent_has_hunt_units_and_spawn_takes_no_units(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    bound: list[Any] = []
    original = ScriptedChatModel.bind_tools

    def record(self: ScriptedChatModel, tools: Any, **kwargs: Any) -> Any:
        bound.append({tool.name: tool for tool in tools})
        return original(self, tools, **kwargs)

    monkeypatch.setattr(ScriptedChatModel, "bind_tools", record)
    env.script.main = [stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    main = next(tools for tools in bound if "spawn_subagent" in tools)
    assert "hunt_units" in main
    assert set(main["hunt_units"].args) == {"prompt", "attachments"}
    assert "units" not in main["spawn_subagent"].args
    assert "units" not in main["spawn_subagent"].description


@needs_node
def test_with_hunters_agent_there_is_no_hunt_units_and_spawn_takes_units(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    bound: list[Any] = []
    original = ScriptedChatModel.bind_tools

    def record(self: ScriptedChatModel, tools: Any, **kwargs: Any) -> Any:
        bound.append({tool.name: tool for tool in tools})
        return original(self, tools, **kwargs)

    monkeypatch.setattr(ScriptedChatModel, "bind_tools", record)
    env.script.main = [stops_open]

    run = env.start(bookkeeping="muninn")

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    main = next(tools for tools in bound if "spawn_subagent" in tools)
    assert "hunt_units" not in main
    assert "units" in main["spawn_subagent"].args


@needs_node
def test_one_call_starts_a_hunter_for_each_planned_unit_and_never_more_than_the_limit_at_once(
    env: Env,
) -> None:
    lock = threading.Lock()
    running = [0]
    peak = [0]
    arrivals = itertools.count()
    pair = threading.Barrier(2, timeout=5)

    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
            arrival = next(arrivals)
        if arrival < 2:
            pair.wait()
        time.sleep(0.05)
        with lock:
            running[0] -= 1
        return covers(messages)

    env.script.sub = answer
    env.script.main = [five_units, hunt(), stops_open]

    run = start(env, max_subagents=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert peak[0] == 2
    given = {
        unit_of(request.messages): agent_of(request.messages) for request in env.requests("general")
    }
    assert sorted(given) == sorted(FIVE_IDS)
    assert sorted(given.values()) == [f"hunter-{n}" for n in range(1, 6)]
    ledger = ledger_of_run(env, run)
    for coverage_id, agent in given.items():
        unit = ledger[coverage_id]
        assert (unit["status"], unit["agent_id"]) == ("covered", agent)
        assert unit["local_checks"][0]["agent_id"] == agent
    kept = env.store.node_bookkeeping(run.id, "audit") / "replies"
    assert sorted(path.name for path in kept.iterdir()) == [f"hunter-{n}.json" for n in range(1, 6)]


@needs_node
def test_the_summary_names_each_unit_with_its_hunter_and_the_line_about_the_time_once(
    env: Env,
) -> None:
    env.script.sub = covers
    env.script.main = [five_units, hunt(), stops_open]

    run = start(env, minutes=10)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = tool_reply(env, 2)
    assert reply.splitlines()[0] == "hunt_units: 5 units planned, 5 hunters ran"
    for number in range(1, 6):
        assert (
            f"u{number} | hunter-{number}\napplied the reply of hunter-{number} to 1 unit:" in reply
        )
        assert f"u{number} covered" in reply
    assert reply.count("hunting time left:") == 1
    assert reply.splitlines()[-1].startswith("hunting time left:")


@needs_node
def test_the_message_of_a_hunter_holds_the_prompt_the_attachment_once_its_id_and_its_unit(
    env: Env,
) -> None:
    env.script.sub = covers
    env.script.main = [five_units, hunt(attachments=[{"path": "/target/app.py"}]), stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    messages = hunter_texts(env)
    assert sorted(messages) == [f"hunter-{n}" for n in range(1, 6)]
    for agent, message in messages.items():
        mine = next(
            coverage_id
            for coverage_id in FIVE_IDS
            if f"holds the coverage_id {coverage_id} once" in message
        )
        assert message.startswith(HUNT), agent
        assert message.count("SELECT 1") == 1, agent
        assert agent in message
        assert f'"coverage_id": "{mine}"' in message
        assert '"starting_paths"' in message
        assert "src/router.ts" in message
        for other in FIVE_IDS:
            assert (other in message) == (other == mine), (agent, other)
        positions = [
            message.index(HUNT),
            message.index("SELECT 1"),
            message.index(f"your agent_id: {agent}"),
            message.index('"coverage_id"'),
            message.index("Your reply is the skill's structured hunter result"),
        ]
        assert positions == sorted(positions), agent
        for left_out in ('"status"', '"agent_id"', '"reviewed_paths"', '"local_checks"'):
            assert left_out not in message.split("your agent_id:")[1].split("Your reply")[0], (
                left_out
            )


@needs_node
def test_the_assignment_of_a_unit_planned_again_keeps_only_the_reason_of_each_attempt(
    env: Env,
) -> None:
    def reassign(messages: Sequence[BaseMessage]) -> AIMessage:
        return calls(("reassign_unit", {"unit": "u1", "reason": "RETRY-REASON the first pass"}))

    env.script.sub = covers
    env.script.main = [
        lambda messages: calls(("add_units", {"units": [new_unit_arguments(FIVE_REFS[0])]})),
        hunt(),
        reassign,
        hunt(),
        stops_open,
    ]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    second = hunter_texts(env)["hunter-2"]
    assert "RETRY-REASON the first pass" in second
    assert '"reassignment_reason"' in second
    assert '"wave": 2' in second
    assert '"local_checks"' not in second
    assert "The owner check applies before the update." not in second


@needs_node
def test_an_agent_id_the_run_used_already_is_skipped(env: Env) -> None:
    env.script.sub = lambda messages: (
        covers(messages) if messages[1].text.startswith(HUNT) else text("noted")
    )
    env.script.main = [
        five_units,
        lambda messages: calls(spawn("NOTE", role="general", agent_id="hunter-1")),
        hunt(),
        stops_open,
    ]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = tool_reply(env, 3)
    assert [line for line in reply.splitlines() if re.fullmatch(r"u\d \| \S+", line)] == [
        f"u{n} | hunter-{n + 1}" for n in range(1, 6)
    ]
    assert sorted(str(agent) for agent in owners(env, run).values()) == [
        f"hunter-{n}" for n in range(2, 7)
    ]


@needs_node
def test_a_reply_that_does_not_fit_its_unit_goes_back_and_the_corrected_reply_is_applied(
    env: Env,
) -> None:
    answers: dict[str, int] = {}
    lock = threading.Lock()

    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        agent = agent_of(messages)
        with lock:
            answers[agent] = answers.get(agent, 0) + 1
            first = answers[agent] == 1
        if agent == "hunter-2" and first:
            other = next(
                coverage_id for coverage_id in FIVE_IDS if coverage_id != unit_of(messages)
            )
            return text(hunter_reply_for(other, agent))
        return covers(messages)

    env.script.sub = answer
    env.script.main = [five_units, hunt(), stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert statuses(env, run) == ["covered"] * 5
    [two] = [sub for sub in env.store.list_subagents(run.id, "audit") if sub.agent_id == "hunter-2"]
    assert two.send_backs == 1
    assert answers["hunter-2"] == 2


@needs_node
def test_a_hunter_whose_model_call_fails_leaves_its_unit_planned_and_the_others_settle(
    env: Env,
) -> None:
    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        if agent_of(messages) == "hunter-3":
            raise ModelCallError("API call failed: the model is overloaded\nsecond line")
        return covers(messages)

    env.script.sub = answer
    env.script.main = [five_units, hunt(), stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = tool_reply(env, 2)
    [part] = [block for block in reply.split("\n\n") if block.startswith("u3 | hunter-3")]
    assert "error: the sub-agent failed: API call failed: the model is overloaded" in part
    assert "u3 planned again with no owner" in part
    assert "second line" not in part
    assert "Call hunt_units again" in reply
    ledger = ledger_of_run(env, run)
    assert sorted(statuses(env, run)) == ["covered"] * 4 + ["planned"]
    planned = [unit for unit in ledger.values() if unit["status"] == "planned"]
    assert [unit["agent_id"] for unit in planned] == [None]


@needs_node
def test_a_planned_again_unit_is_hunted_by_the_next_call(env: Env) -> None:
    failing = [True]

    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        if agent_of(messages) == "hunter-3" and failing[0]:
            failing[0] = False
            raise ModelCallError("API call failed: the model is overloaded")
        return covers(messages)

    env.script.sub = answer
    env.script.main = [five_units, hunt(), hunt(), stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert statuses(env, run) == ["covered"] * 5
    again = tool_reply(env, 3)
    assert again.splitlines()[0] == "hunt_units: 1 unit planned, 1 hunter ran"
    assert "u3 | hunter-6" in again


@needs_node
def test_after_the_hunting_time_the_call_starts_no_hunter_and_defers_the_planned_units(
    env: Env, clock: Clock
) -> None:
    def late(messages: Sequence[BaseMessage]) -> AIMessage:
        clock.pass_minutes(11)
        return hunt()(messages)

    env.script.sub = covers
    env.script.main = [five_units, late, stops_open]

    run = start(env, minutes=10)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    refused = tool_reply(env, 2)
    assert refused.startswith("error: no sub-agent started: the hunting time of 10 minutes is over")
    assert "deferred 5 units" in refused
    assert "no other hunter and no other coverage critic" in refused
    assert env.store.list_subagents(run.id, "audit") == []
    assert env.requests("general") == []
    units = ledger_of_run(env, run).values()
    assert [(unit["status"], unit["unresolved"]) for unit in units] == [
        ("deferred", [HUNTING_TIME_OVER])
    ] * 5


@needs_node
def test_a_hunter_that_waits_for_a_slot_past_the_limit_is_not_started_and_its_unit_is_deferred(
    env: Env, clock: Clock
) -> None:
    def slow(messages: Sequence[BaseMessage]) -> AIMessage:
        clock.pass_minutes(11)
        return covers(messages)

    env.script.sub = slow
    env.script.main = [five_units, hunt(), stops_open]

    run = start(env, max_subagents=1, minutes=10)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert len(env.requests("general")) == 1
    reply = tool_reply(env, 2)
    assert reply.count("no other hunter and no other coverage critic") == 1
    assert reply.count("the hunting time of 10 minutes is over") == 1
    assert "hunting time left" not in reply
    assert sorted(statuses(env, run)) == ["covered", "deferred", "deferred", "deferred", "deferred"]
    assert sorted(
        unit["unresolved"] == [HUNTING_TIME_OVER] for unit in ledger_of_run(env, run).values()
    ) == [
        False,
        True,
        True,
        True,
        True,
    ]


@needs_node
def test_with_no_planned_unit_the_call_starts_nothing_and_says_so(env: Env) -> None:
    def not_hunted(messages: Sequence[BaseMessage]) -> AIMessage:
        units = [
            new_unit_arguments(refs, status="out_of_scope", unresolved=["Outside the boundary."])
            for refs in FIVE_REFS
        ]
        return calls(("add_units", {"units": units}))

    env.script.main = [not_hunted, hunt(), stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert tool_reply(env, 2) == NO_UNIT
    assert env.store.list_subagents(run.id, "audit") == []


@needs_node
def test_with_no_ledger_at_all_the_call_says_that_no_unit_is_planned(env: Env) -> None:
    env.script.main = [hunt(), stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert tool_reply(env, 1) == NO_UNIT


@needs_node
def test_a_bad_attachment_starts_no_hunter_and_takes_no_agent_id(env: Env) -> None:
    env.script.sub = covers
    env.script.main = [
        five_units,
        hunt(attachments=[{"path": "/target/missing.py"}]),
        hunt(),
        stops_open,
    ]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert tool_reply(env, 2).startswith("error: no sub-agent started:")
    assert "u1 | hunter-1" in tool_reply(env, 3)
    assert statuses(env, run) == ["covered"] * 5


@needs_node
def test_a_usage_limit_in_one_hunter_is_raised_after_the_others_finished_and_settled(
    env: Env,
) -> None:
    together = threading.Barrier(5, timeout=5)
    raised = threading.Event()

    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        together.wait()
        if agent_of(messages) == "hunter-2":
            raised.set()
            raise UsageLimitError("usage limit reached")
        assert raised.wait(5)
        time.sleep(0.05)
        return covers(messages)

    env.script.sub = answer
    env.script.main = [five_units, hunt(), stops_open]
    before = set(threading.enumerate())

    run = start(env, max_subagents=5)

    assert run.status is RunStatus.STOPPED
    assert run.stop_reason == "usage limit reached"
    assert sorted(statuses(env, run)) == ["covered"] * 4 + ["planned"]
    ledger = ledger_of_run(env, run)
    assert sorted(unit["agent_id"] for unit in ledger.values() if unit["agent_id"]) == [
        "hunter-1",
        "hunter-3",
        "hunter-4",
        "hunter-5",
    ]
    time.sleep(0.2)
    assert [thread for thread in threading.enumerate() if thread not in before] == []


@needs_node
def test_two_calls_in_one_reply_give_no_unit_two_hunters(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    count = itertools.count(1)
    original = Hunters.hunt_units
    saw_the_second_wait: list[bool] = []

    @functools.wraps(original)
    def counted(self: Hunters, *args: Any, **kwargs: Any) -> str:
        if next(count) == 2:
            entered.set()
        return original(self, *args, **kwargs)

    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        saw_the_second_wait.append(entered.wait(5))
        return covers(messages)

    monkeypatch.setattr(Hunters, "hunt_units", counted)
    env.script.sub = answer
    env.script.main = [
        five_units,
        lambda messages: calls(("hunt_units", {"prompt": HUNT}), ("hunt_units", {"prompt": HUNT})),
        stops_open,
    ]

    run = start(env, max_subagents=2)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert saw_the_second_wait == [True] * 5
    assert len(env.requests("general")) == 5
    replies = sorted(reply.text for reply in tool_outputs(env.requests("main")[2].messages)[-2:])
    assert NO_UNIT in replies
    assert (
        sum(reply.startswith("hunt_units: 5 units planned, 5 hunters ran") for reply in replies)
        == 1
    )
    assert sorted(str(agent) for agent in owners(env, run).values()) == [
        f"hunter-{n}" for n in range(1, 6)
    ]
    assert statuses(env, run) == ["covered"] * 5


def long_hardening(label: str) -> list[str]:
    return [f"{label} entry {number}: " + "x" * 2_900 for number in range(2)]


def hardening_hunter(long_for: Sequence[str], failing: str | None = None) -> Turn:
    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        agent = agent_of(messages)
        if agent == failing:
            raise ModelCallError("API call failed: the model is overloaded\nsecond line")
        entry = hunter_entry(unit_of(messages), agent_id=agent)
        reply = hunter_reply([entry], hardening=long_hardening(agent) if agent in long_for else [])
        return text(json.dumps(reply))

    return answer


@needs_node
def test_a_call_whose_hunters_report_long_entries_stays_within_the_limit_and_keeps_each_unit(
    env: Env,
) -> None:
    agents = [f"hunter-{number}" for number in range(1, 6)]
    env.script.sub = hardening_hunter(agents, failing="hunter-3")
    env.script.main = [five_units, hunt(), stops_open]

    run = start(env, minutes=10)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = tool_reply(env, 2)
    assert len(reply) <= MAX_REPORTED_CHARACTERS
    assert reply.splitlines()[0] == "hunt_units: 5 units planned, 5 hunters ran"
    blocks = {block.splitlines()[0]: block for block in reply.split("\n\n")}
    for number in range(1, 6):
        assert f"u{number} | hunter-{number}" in blocks, f"unit {number} keeps its line"
    for number in (1, 2, 4, 5):
        block = blocks[f"u{number} | hunter-{number}"]
        assert block.splitlines()[1] == f"applied the reply of hunter-{number} to 1 unit:"
        assert "more characters left out" in block, f"the part of unit {number} says it was cut"
        assert f"the whole reply is /replies/hunter-{number}.json" in block
    failed = blocks["u3 | hunter-3"]
    assert "error: the sub-agent failed: API call failed: the model is overloaded" in failed
    assert "u3 planned again with no owner" in failed
    assert "left out" not in failed
    assert "Call hunt_units again" in reply
    assert reply.splitlines()[-1].startswith("hunting time left:")


@needs_node
def test_a_call_whose_parts_fit_cuts_nothing(env: Env) -> None:
    agents = ["hunter-1", "hunter-2", "hunter-3"]
    env.script.sub = hardening_hunter(agents)
    env.script.main = [five_units, hunt(), stops_open]

    run = start(env)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = tool_reply(env, 2)
    assert 6_000 < len(reply) <= MAX_REPORTED_CHARACTERS
    assert "left out" not in reply
    for agent in agents:
        for entry in long_hardening(agent):
            assert f"- {entry}" in reply, f"{agent} keeps its whole entry"


@needs_node
def test_a_hunter_that_fails_after_the_hunting_time_gets_no_call_again_note(
    env: Env, clock: Clock
) -> None:
    together = threading.Barrier(5, timeout=5)

    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        together.wait()
        if agent_of(messages) == "hunter-3":
            clock.pass_minutes(11)
            raise ModelCallError("API call failed: the model is overloaded")
        return covers(messages)

    env.script.sub = answer
    env.script.main = [five_units, hunt(), stops_open]

    run = start(env, max_subagents=5, minutes=10)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = tool_reply(env, 2)
    assert "Call hunt_units again" not in reply
    assert reply.splitlines()[-1].startswith("the hunting time of 10 minutes is over")
    assert "hunting time left" not in reply


@needs_node
def test_the_head_line_counts_the_hunters_the_hunting_time_stopped_as_not_started(
    env: Env, clock: Clock
) -> None:
    def slow(messages: Sequence[BaseMessage]) -> AIMessage:
        clock.pass_minutes(11)
        return covers(messages)

    env.script.sub = slow
    env.script.main = [five_units, hunt(), stops_open]

    run = start(env, max_subagents=1, minutes=10)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert tool_reply(env, 2).splitlines()[0] == (
        "hunt_units: 5 units planned, 1 hunter ran, 4 not started"
    )
