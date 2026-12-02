import threading
from collections.abc import Callable, Sequence

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from test_hunt_units import (
    agent_of,
    covers,
    five_units,
    hunt,
    hunter_reply_for,
    unit_of,
)
from test_hunt_units import start as start_hunting
from test_running_audit_nodes import (
    GOOD_JSON,
    Env,
    ledger_of_run,
    main_reply_to_the_spawn,
    replies_by_send_back,
    spawn_once_then_finish,
    stops_open,
    tool_reply,
)
from test_running_audit_nodes import env as running_env  # noqa: F401
from test_verifier_tools import (
    FIRST,
    TITLE,
    Answer,
    hunted,
    recorded,
    records_of,
    reply_to,
    says_verdict,
    says_verified,
    scripted,
    summary_lines,
    verify,
    verify_records,
)
from test_verifier_tools import start as start_verifying

from fakes import text
from muninn.core.models import RunStatus

CLAIMED = "hunter-2"


@pytest.fixture
def env(running_env: Env) -> Env:  # noqa: F811
    return running_env


class ScriptedHunters:
    """The scripted hunters of five units. `change` rewrites the reply that CLAIMED gives to its
    first message, and `count` is the number of messages each hunter got."""

    def __init__(self, change: Callable[[str, str], str]) -> None:
        self.change = change
        self.count: dict[str, int] = {}
        self._lock = threading.Lock()

    def __call__(self, messages: Sequence[BaseMessage]) -> AIMessage:
        agent = agent_of(messages)
        with self._lock:
            self.count[agent] = self.count.get(agent, 0) + 1
            first = self.count[agent] == 1
        if agent == CLAIMED and first:
            return text(self.change(unit_of(messages), agent))
        return covers(messages)


def fenced(reply: str, opening: str = "```json") -> str:
    return f"{opening}\n{reply}\n```"


def handle_of(agent: str) -> str:
    """The handle of the unit that the hunter was given: hunt_units gives u1 to hunter-1, u2 to
    hunter-2, and so on."""
    return "u" + agent.removeprefix("hunter-")


def given_to_the_claimed_hunter(env: Env) -> None:
    assert f"{handle_of(CLAIMED)} | {CLAIMED}" in tool_reply(env, 2)


def run_hunters(env: Env, change: Callable[[str, str], str]) -> tuple[ScriptedHunters, str]:
    hunters = ScriptedHunters(change)
    env.script.sub = hunters
    env.script.main = [five_units, hunt(), stops_open]
    run = start_hunting(env)
    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [claimed] = [
        sub for sub in env.store.list_subagents(run.id, "audit") if sub.agent_id == CLAIMED
    ]
    assert claimed.send_backs == hunters.count[CLAIMED] - 1
    statuses = [unit["status"] for unit in ledger_of_run(env, run).values()]
    return hunters, ",".join(sorted(set(statuses))) + f":{claimed.send_backs}"


@pytest.mark.parametrize("opening", ["```json", "```", "```JSON", "  ```Json  "])
def test_a_hunter_reply_in_one_code_fence_is_applied_without_a_send_back(
    env: Env, opening: str
) -> None:
    hunters, outcome = run_hunters(
        env, lambda unit, agent: fenced(hunter_reply_for(unit, agent), opening)
    )

    assert hunters.count[CLAIMED] == 1, "the hunter got a second message"
    assert outcome == "covered:0"


def test_a_hunter_reply_with_prose_before_the_fence_still_goes_back(env: Env) -> None:
    hunters, outcome = run_hunters(
        env, lambda unit, agent: "Here is my reply.\n" + fenced(hunter_reply_for(unit, agent))
    )

    assert hunters.count[CLAIMED] == 2
    assert outcome == "covered:1"


def test_a_hunter_reply_with_two_code_fences_still_goes_back(env: Env) -> None:
    hunters, outcome = run_hunters(
        env,
        lambda unit, agent: (
            fenced(hunter_reply_for(unit, agent)) + "\n\n" + fenced(hunter_reply_for(unit, agent))
        ),
    )

    assert hunters.count[CLAIMED] == 2
    assert outcome == "covered:1"


def test_a_hunter_that_writes_the_handle_of_its_own_unit_is_applied_without_a_send_back(
    env: Env,
) -> None:
    hunters, outcome = run_hunters(
        env, lambda unit, agent: hunter_reply_for(handle_of(agent), agent)
    )

    given_to_the_claimed_hunter(env)
    assert hunters.count[CLAIMED] == 1, "the hunter got a second message"
    assert outcome == "covered:0"


def test_a_hunter_that_writes_the_handle_of_a_unit_it_was_not_given_still_goes_back(
    env: Env,
) -> None:
    def other(unit: str, agent: str) -> str:
        return hunter_reply_for("u3", agent)

    hunters, outcome = run_hunters(env, other)

    given_to_the_claimed_hunter(env)
    assert hunters.count[CLAIMED] == 2
    assert outcome == "covered:1"


def test_a_hunter_that_writes_the_handle_in_a_code_fence_is_applied_without_a_send_back(
    env: Env,
) -> None:
    hunters, outcome = run_hunters(
        env, lambda unit, agent: fenced(hunter_reply_for(handle_of(agent), agent))
    )

    given_to_the_claimed_hunter(env)
    assert hunters.count[CLAIMED] == 1
    assert outcome == "covered:0"


def in_a_fence(answer: Answer) -> Answer:
    def wrapped(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        return text(fenced(answer(messages, fingerprint).text))

    return wrapped


def test_a_candidate_verifier_reply_in_one_code_fence_is_applied_without_a_send_back(
    env: Env,
) -> None:
    scripted(env, verifier=in_a_fence(says_verdict))

    run = start_verifying(env, *hunted(), verify(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [mine] = [
        sub
        for sub in env.store.list_subagents(run.id, "audit")
        if (sub.agent_id or "").startswith("candidate-verifier")
    ]
    assert (mine.send_backs, mine.model_calls) == (0, 1)
    assert records_of(env, run)[FIRST]["title"] == TITLE
    reply = reply_to(env, 3)
    assert summary_lines(reply)[FIRST][3] == "applied"
    assert "/replies/candidate-verifier-1.json" in reply


def test_a_record_verifier_reply_in_one_code_fence_is_applied_without_a_send_back(
    env: Env,
) -> None:
    scripted(env, record_verifier=in_a_fence(says_verified))

    run = start_verifying(env, *recorded(), verify_records(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [mine] = [
        sub
        for sub in env.store.list_subagents(run.id, "audit")
        if (sub.agent_id or "").startswith("record-verifier")
    ]
    assert (mine.send_backs, mine.model_calls) == (0, 1)
    assert "verified, nothing to change" in reply_to(env, 4)


def test_a_candidate_verifier_reply_with_prose_before_the_fence_still_goes_back(
    env: Env,
) -> None:
    def prose(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        asked = sum(1 for message in messages if message.type == "human")
        reply = says_verdict(messages, fingerprint).text
        return text(f"Here it is.\n{fenced(reply)}" if asked == 1 else reply)

    scripted(env, verifier=prose)

    run = start_verifying(env, *hunted(), verify(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [mine] = [
        sub
        for sub in env.store.list_subagents(run.id, "audit")
        if (sub.agent_id or "").startswith("candidate-verifier")
    ]
    assert (mine.send_backs, mine.model_calls) == (1, 2)


WITH_LINE_SEPARATOR = '{"verdict": "needs_validation", "note": "a\u2028b"}'


def spawned_once(env: Env, reply: str) -> tuple[str, int]:
    """What the main agent got from a sub-agent it started with spawn_subagent and no units,
    which replied `reply`, and how often muninn sent that reply back."""
    env.script.sub = replies_by_send_back(reply)
    env.script.main = spawn_once_then_finish()
    run = env.start()
    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [record] = env.store.list_subagents(run.id, "audit")
    return main_reply_to_the_spawn(env), record.send_backs


@pytest.mark.parametrize("opening", ["```json", "``` json", "```\tJSON"])
def test_a_fenced_json_reply_of_a_sub_agent_without_units_reaches_the_main_agent_unfenced(
    env: Env, opening: str
) -> None:
    assert spawned_once(env, fenced(GOOD_JSON, opening)) == (GOOD_JSON, 0)


def test_a_fenced_json_reply_keeps_a_line_separator_inside_a_string(env: Env) -> None:
    assert spawned_once(env, fenced(WITH_LINE_SEPARATOR)) == (WITH_LINE_SEPARATOR, 0)


def test_a_fence_of_text_that_is_not_json_reaches_the_main_agent_as_it_is(env: Env) -> None:
    notes = fenced("the router checks the token on every path", "```")

    assert spawned_once(env, notes) == (notes, 0)


def test_a_fenced_json_reply_with_windows_line_endings_reaches_the_main_agent_unfenced(
    env: Env,
) -> None:
    assert spawned_once(env, f"```json\r\n{GOOD_JSON}\r\n```") == (GOOD_JSON, 0)
