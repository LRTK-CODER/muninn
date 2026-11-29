import hashlib
from typing import Any

import pytest
from langchain_core.messages import SystemMessage
from test_hunt_units import five_units
from test_hunting_audit import not_hunted, writes
from test_running_audit_nodes import (
    SKILL,
    Env,
    critic_reply,
    muninn_messages,
    stop,
    stops_open,
)
from test_running_audit_nodes import env as running_env  # noqa: F401

from audit_fixtures import needs_node
from fakes import ScriptedChatModel
from muninn.core.audit import OpenUnit, OpenWork
from muninn.core.flow import Flow
from muninn.core.models import Run, RunStatus
from muninn.flow.audit import BOOKKEEPING_NOTICE, MAIN_INSTRUCTIONS, bookkeeping_notice
from muninn.flow.audit_work import HUNTING, HUNTING_BY_MUNINN, work_message
from muninn.flow.hunting import hunting_notice

BOOKKEEPING_SHA = "b7bf76b3fddf78cc92df462ad6100877bb3f92bcf56e1610a10d8a6a76e1db6c"
HUNTING_10_SHA = "ff09498ebf4a235f64aece035a792f2478052e880106cf09b0b8e3ee25cc344d"
PLANNED_WORK_SHA = "fbcab5d34ea3db5b5e33ffe3b4d7697ad94c998ff6be02fd9b8800a19624f872"
PLANNED = OpenWork((), (OpenUnit("u", "planned", None),), ())


@pytest.fixture
def env(running_env: Env) -> Env:  # noqa: F811
    return running_env


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def test_with_agent_hunters_the_three_texts_are_what_they_were_before_the_option() -> None:
    assert sha(BOOKKEEPING_NOTICE) == BOOKKEEPING_SHA
    assert bookkeeping_notice("agent") == BOOKKEEPING_NOTICE
    assert sha(hunting_notice(10)) == HUNTING_10_SHA
    assert hunting_notice(10, hunters="agent") == hunting_notice(10)
    assert sha(work_message(PLANNED, 1)) == PLANNED_WORK_SHA
    assert sha(work_message(PLANNED, 1, muninn_keeps_ledger=True)) == PLANNED_WORK_SHA
    assert work_message(PLANNED, 1, muninn_starts_hunters=False) == work_message(PLANNED, 1)


def test_with_muninn_hunters_the_notice_describes_hunt_units_and_not_units_of_spawn() -> None:
    notice = bookkeeping_notice("muninn")

    agent = bookkeeping_notice("agent")
    assert notice.startswith(agent[: agent.index("- apply_reply(agent_id)")])
    assert "\n\nhunt_units starts one general hunter" in notice
    assert "hunter-<n>" in notice
    assert "takes no list of units" in notice
    assert "spawn_subagent takes no units" in notice
    assert "spawn_subagent also takes units" not in notice
    assert "verify_candidates and verify_records each start one verifier" in notice


def test_with_muninn_hunters_the_hunting_notice_says_hunt_units_starts_no_hunter() -> None:
    muninn = hunting_notice(10, hunters="muninn")

    assert "- hunt_units starts no hunter. A hunter that is running ends as before." in muninn
    assert "spawn_subagent refuses a call that gives units" not in muninn
    assert "spawn_subagent refuses a call that gives units" in hunting_notice(10)
    agent = hunting_notice(10).replace("spawn_subagent refuses a call that gives units", "X")
    after_the_time = (
        " apply_reply refuses a hunter's reply from a sub-agent that started after the time was "
        "over, and still applies the reply of a sub-agent that started before it and the "
        "replies of verifiers."
    )
    assert after_the_time in agent
    assert muninn.replace("hunt_units starts no hunter", "X") == agent.replace(
        after_the_time, " apply_reply still applies the replies of verifiers."
    )


def test_with_muninn_hunters_the_work_message_tells_the_agent_to_call_hunt_units() -> None:
    message = work_message(PLANNED, 1, muninn_keeps_ledger=True, muninn_starts_hunters=True)

    assert "- Call hunt_units with the hunter's prompt." in message
    assert (
        "Defer a planned unit that needs no hunter in a reply before that call, and deal with "
        "each part of its summary that reports a hunter that failed."
    ) in message
    assert HUNTING not in message
    assert "spawn_subagent" not in message
    assert message == work_message(PLANNED, 1).replace(HUNTING, HUNTING_BY_MUNINN)


def system_text(env: Env, run_flow: Flow) -> str:
    env.script.main = [stops_open]
    env.script.main_calls = 0
    env.model.requests.clear()
    run = env.engine().start(env.project, run_flow)
    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [system] = [m for m in env.requests("main")[0].messages if isinstance(m, SystemMessage)]
    return system.text


@needs_node
def test_the_instructions_of_the_main_agent_name_hunt_units_only_with_muninn_hunters(
    env: Env,
) -> None:
    kept = env.flow(4, bookkeeping="muninn").model_dump()
    kept["nodes"][0]["hunting_minutes"] = 10
    agent = Flow.model_validate(kept)
    muninn_data = {**kept, "nodes": [{**kept["nodes"][0], "hunters": "muninn"}]}
    muninn = Flow.model_validate(muninn_data)
    head = MAIN_INSTRUCTIONS.format(skill=SKILL, limit=4)

    assert system_text(env, agent) == head + BOOKKEEPING_NOTICE + hunting_notice(10)
    assert system_text(env, muninn) == (
        head + bookkeeping_notice("muninn") + hunting_notice(10, hunters="muninn")
    )


@needs_node
@pytest.mark.parametrize(
    ("hunters", "tool"), [("agent", "spawn_subagent"), ("muninn", "hunt_units")]
)
def test_the_work_message_a_gated_audit_gets_names_the_tool_that_starts_the_hunters(
    env: Env, hunters: str, tool: str
) -> None:
    data = env.flow(4, critic_rounds=1, bookkeeping="muninn").model_dump()
    data["nodes"][0]["hunters"] = hunters
    env.script.main = [five_units, stops_open]

    run = env.engine().start(env.project, Flow.model_validate(data))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [first, *_] = [m for m in muninn_messages(env, run) if "Units with no result (5)" in m]
    assert (f"with {tool} and an agent_id" in first) == (hunters == "agent")
    assert ("Call hunt_units with the hunter's prompt" in first) == (hunters == "muninn")
    assert (tool in first) is True


def start_with_critic(env: Env, hunters: str) -> tuple[Run, str]:
    data = env.flow(4, critic_rounds=2, bookkeeping="muninn").model_dump()
    data["nodes"][0]["hunters"] = hunters
    env.script.main = [not_hunted, writes("architecture.md", "REPORT.md"), stop]
    env.script.critic = [critic_reply(missing=1), critic_reply()]

    run = env.engine().start(env.project, Flow.model_validate(data))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, correction] = muninn_messages(env, run)
    assert "coverage round 1 of 2" in correction
    return run, correction


AGENT_CRITIC_LINE = (
    "- Start a hunter sub-agent for each planned unit, or for closely related units, and "
    "record each hunter's result in the ledger.\n"
)


@needs_node
def test_with_agent_hunters_the_critic_correction_tells_the_agent_to_start_a_hunter(
    env: Env,
) -> None:
    _, correction = start_with_critic(env, "agent")

    assert AGENT_CRITIC_LINE in correction
    assert "hunt_units" not in correction


@needs_node
def test_with_muninn_hunters_the_critic_correction_tells_the_agent_to_call_hunt_units(
    env: Env,
) -> None:
    _, correction = start_with_critic(env, "muninn")

    assert f"- {HUNTING_BY_MUNINN}\n" in correction
    assert "Start a hunter sub-agent" not in correction
    assert "spawn_subagent" not in correction


def test_with_agent_hunters_the_recording_step_is_what_it_was_before_the_option() -> None:
    work = OpenWork((), (OpenUnit("u", "in_progress", "hunter-1"),), ())
    recording = (
        "- Record the result of each in_progress unit's agent in the ledger. Where that agent "
        "gave no usable result, set the unit back to planned as the skill says and give it to a "
        "new hunter with a new agent_id.\n"
    )

    assert recording in work_message(work, 1)
    assert recording in work_message(work, 1, muninn_starts_hunters=False)


def test_with_muninn_hunters_the_recording_step_says_to_plan_the_unit_and_call_hunt_units() -> None:
    work = OpenWork((), (OpenUnit("u", "in_progress", "hunter-1"),), ())

    message = work_message(work, 1, muninn_keeps_ledger=True, muninn_starts_hunters=True)

    assert "- Record the result of each in_progress unit's agent in the ledger." in message
    assert "hunt_units" in message
    assert "give it to a new hunter" not in message
    assert "new agent_id" not in message
    assert "Start a hunter" not in message


APPLY_REPLY_LINE_MUNINN = (
    "- apply_reply(agent_id) copies the last reply of a verifier into the two files by the "
    "skill's rules. A candidate verifier's reply is written as a record, and each unit that "
    "lists its fingerprint gets a source check owned by that verifier. A record verifier's "
    "replace puts its record in place of the one it checked. It returns a short summary and "
    "refuses a reply it cannot apply with the reason. It refuses a hunter's reply: a unit is "
    "hunted only through hunt_units.\n"
)
APPLY_REPLY_DESCRIPTION_MUNINN = (
    "Apply the last reply of a verifier that you started with spawn_subagent to the ledger and "
    "the records, by the skill's rules. agent_id is the agent_id the sub-agent was started with. "
    "A candidate verifier's reply writes its record to /output/findings.json and adds a source "
    "check to each unit that lists the fingerprint. A record verifier's replace puts its record "
    "in place of the one it checked, and verified changes nothing. A hunter's reply is refused: "
    "a unit is hunted only through hunt_units. A reply that cannot be applied is refused with "
    "the reason and nothing changes. Returns a short summary."
)
REASSIGN_LINE_MUNINN = (
    "- reassign_unit is refused. apply_reply still applies the replies of verifiers.\n"
)


def flow_with(env: Env, hunters: str) -> Flow:
    data = env.flow(4, bookkeeping="muninn").model_dump()
    data["nodes"][0]["hunting_minutes"] = 10
    data["nodes"][0]["hunters"] = hunters
    return Flow.model_validate(data)


def apply_reply_description(env: Env, monkeypatch: pytest.MonkeyPatch, hunters: str) -> str:
    bound: list[dict[str, Any]] = []
    original = ScriptedChatModel.bind_tools

    def record(self: ScriptedChatModel, tools: Any, **kwargs: Any) -> Any:
        bound.append({tool.name: tool for tool in tools})
        return original(self, tools, **kwargs)

    monkeypatch.setattr(ScriptedChatModel, "bind_tools", record)
    system_text(env, flow_with(env, hunters))
    main = next(tools for tools in bound if "apply_reply" in tools)
    return str(main["apply_reply"].description)


@needs_node
def test_with_muninn_hunters_the_instructions_do_not_say_apply_reply_applies_a_hunters(
    env: Env,
) -> None:
    instructions = system_text(env, flow_with(env, "muninn"))

    assert APPLY_REPLY_LINE_MUNINN in instructions
    assert "A hunter's reply gives each unit it names its disposition" not in instructions
    assert REASSIGN_LINE_MUNINN in instructions
    assert "refuses a hunter's reply from a sub-agent that started" not in instructions


@needs_node
def test_with_muninn_hunters_the_description_of_apply_reply_says_a_hunters_reply_is_refused(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    description = apply_reply_description(env, monkeypatch, "muninn")

    assert description == APPLY_REPLY_DESCRIPTION_MUNINN


@needs_node
def test_with_agent_hunters_apply_reply_is_still_described_as_applying_a_hunters(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    description = apply_reply_description(env, monkeypatch, "agent")

    assert "A hunter's reply gives each unit it names" in description
    assert "A hunter's reply gives each unit it names its disposition" in system_text(
        env, flow_with(env, "agent")
    )
