import functools
import itertools
import json
import threading
from collections.abc import Callable, Sequence
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from test_declined_audit import declined_turn
from test_declined_batch_tools import (
    one_unit,
    says_complete,
)
from test_hunt_units import agent_of, covers, hunt, unit_of
from test_hunt_units import clock as running_clock  # noqa: F401
from test_hunting_audit import (
    AGENT_COMPLETE,
    OWN_INCOMPLETE,
    metadata_of,
    passes_the_validators,
    writes,
)
from test_hunting_time import Clock
from test_running_audit_nodes import (
    SCRIPTS,
    Env,
    Turn,
    audit_result,
    calls,
    critic_reply,
    first_message,
    hunting,
    muninn_messages,
    seeded_three,
    stop,
    tool_outputs,
)
from test_running_audit_nodes import env as running_env  # noqa: F401
from test_verifier_tools import (
    FIRST,
    SECOND,
    THIRD,
    hunted,
    put_records,
    record_of,
    record_verifiers,
    reply_to,
    says_verdict,
    says_verified,
    scripted,
    summary_lines,
    verifier_messages,
    verify,
    verify_records,
)
from test_verifier_tools import start as start_verifiers

from audit_fixtures import (
    BILLING_REFS,
    hunter_candidate,
    hunter_entry,
    hunter_reply,
    needs_node,
    needs_validation_record,
    new_unit_arguments,
)
from fakes import text
from muninn.core.flow import Flow
from muninn.core.models import Run, RunStatus
from muninn.flow.audit_check import check_audit_output
from muninn.flow.replies import Replies
from muninn.flow.verifiers import Verifiers

NO_VERIFIER_RAN = "verify_candidates: no verifier ran"
VERIFY_PROMPT = "VERIFY this candidate"
NEW_STEP = (
    "Validate the fingerprints listed above as the skill's Phase 3 says: call verify_candidates "
    "with the verifier's prompt and no fingerprints. It gives each of them to a fresh verifier "
    "and saves the record of each reply it can apply. Deal with each line of its summary that "
    "says a reply was not applied. No target code runs here, so no record is confirmed."
)


@pytest.fixture
def env(running_env: Env) -> Env:  # noqa: F811
    return running_env


@pytest.fixture
def clock(running_clock: Clock) -> Clock:  # noqa: F811
    return running_clock


def left_out(count: int, *fingerprints: str) -> str:
    shown = ", ".join(repr(fingerprint) for fingerprint in fingerprints)
    noun = "target" if count == 1 else "targets"
    return (
        f"muninn: did not start a verifier again for {count} {noun} whose verifier the API "
        f"declined in this audit: {shown}"
    )


def declining(*declined: str) -> Callable[[Sequence[BaseMessage], str], AIMessage]:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        if fingerprint in declined:
            return declined_turn(messages)
        return says_verdict(messages, fingerprint)

    return answer


def declining_once(fingerprint: str) -> Callable[[Sequence[BaseMessage], str], AIMessage]:
    declined: list[str] = []

    def answer(messages: Sequence[BaseMessage], target: str) -> AIMessage:
        if target == fingerprint and not declined:
            declined.append(target)
            return declined_turn(messages)
        return says_verdict(messages, target)

    return answer


def adds_a_candidate_to_the_first_unit(fingerprint: str) -> Turn:
    fields = {"result_fingerprints": [FIRST, fingerprint]}
    return lambda messages: calls(("update_unit", {"unit": "u1", "fields": fields}))


def hunted_one() -> list[Turn]:
    return [one_unit, hunting("hunter-1", "0", ["u1"])]


def gated(env: Env, turns: list[Turn]) -> Run:
    env.script.main = turns
    env.script.critic = [critic_reply()]
    return env.start(bookkeeping="muninn", critic_rounds=2)


def started(env: Env, run: Run, prefix: str) -> list[str]:
    """The agent IDs of the verifiers that started, a declined one included."""
    return sorted(
        sub.agent_id or ""
        for sub in env.store.list_subagents(run.id, "audit")
        if (sub.agent_id or "").startswith(prefix)
    )


def retried_mentions(env: Env, run: Run) -> list[str]:
    return [
        message
        for message in muninn_messages(env, run)[1:]
        if "verify_candidates" in message or FIRST in message
    ]


def test_a_call_with_no_fingerprints_starts_no_verifier_for_a_declined_candidate(
    env: Env,
) -> None:
    scripted(env, verifier=declining(THIRD))

    run = start_verifiers(
        env, *hunted(), put_records(needs_validation_record(SECOND)), verify(), verify()
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert (
        reply_to(env, 4).splitlines()[0]
        == "verify_candidates: 2 verifiers ran: 1 applied, 1 declined"
    )
    assert reply_to(env, 5).splitlines() == [NO_VERIFIER_RAN, left_out(1, THIRD)]
    assert started(env, run, "candidate-verifier") == [
        "candidate-verifier-1",
        "candidate-verifier-2",
    ]


def test_a_call_with_no_fingerprints_starts_a_verifier_for_a_candidate_added_after_a_decline(
    env: Env,
) -> None:
    scripted(env, {0: (FIRST,), 1: (SECOND,)}, verifier=declining(FIRST))

    run = start_verifiers(
        env,
        seeded_three,
        hunting("hunter-1", "0,1", ["u1", "u2"]),
        verify(),
        adds_a_candidate_to_the_first_unit(THIRD),
        verify(),
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    second = reply_to(env, 5).splitlines()
    assert second[0] == "verify_candidates: 1 verifier ran: 1 applied"
    assert list(summary_lines("\n".join(second))) == [THIRD]
    assert second[-1] == left_out(1, FIRST)
    assert second.count(left_out(1, FIRST)) == 1
    assert sorted(verifier_messages(env)) == [SECOND, THIRD]
    assert started(env, run, "candidate-verifier") == [
        f"candidate-verifier-{n}" for n in (1, 2, 3)
    ], "the declined candidate got no second verifier"


def test_a_call_that_names_a_declined_fingerprint_starts_a_verifier_for_it(env: Env) -> None:
    scripted(env, verifier=declining_once(THIRD))

    run = start_verifiers(
        env,
        *hunted(),
        put_records(needs_validation_record(SECOND)),
        verify(),
        verify(fingerprints=[THIRD]),
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    named = reply_to(env, 5)
    assert named.splitlines()[0] == "verify_candidates: 1 verifier ran: 1 applied"
    assert list(summary_lines(named)) == [THIRD]
    assert "did not start a verifier again" not in named
    assert len(started(env, run, "candidate-verifier")) == 3


def test_a_call_of_verify_records_with_no_fingerprints_starts_no_verifier_for_a_declined_record(
    env: Env,
) -> None:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        if fingerprint == SECOND:
            return declined_turn(messages)
        return says_verified(messages, fingerprint)

    scripted(env, record_verifier=answer)

    run = start_verifiers(
        env,
        *hunted(),
        put_records(
            needs_validation_record(FIRST),
            needs_validation_record(SECOND),
            needs_validation_record(THIRD),
        ),
        verify_records(),
        verify_records(),
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    first = reply_to(env, 4)
    assert first.splitlines()[0] == "verify_records: 3 verifiers ran: 2 verified, 1 declined"
    second = reply_to(env, 5).splitlines()
    assert second[0] == "verify_records: 2 verifiers ran: 2 verified"
    assert sorted(summary_lines("\n".join(second))) == [FIRST, THIRD]
    assert second[-1] == left_out(1, SECOND)
    assert second.count(left_out(1, SECOND)) == 1
    assert sorted(record_verifiers(env)) == [FIRST, THIRD]
    assert len(started(env, run, "record-verifier")) == 5, "the declined record got no second one"


@needs_node
def test_the_stop_gate_sends_no_work_round_for_a_candidate_whose_verifier_was_declined(
    env: Env,
) -> None:
    scripted(env, {0: (FIRST,)}, verifier=declining(FIRST))

    run = gated(
        env,
        [*hunted_one(), verify(), writes("architecture.md", "REPORT.md", metadata=AGENT_COMPLETE)],
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert muninn_messages(env, run) == [first_message(run)]
    assert retried_mentions(env, run) == []
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", "verifier_declined")
    assert result.open_work is not None
    assert (result.open_work.rounds, result.open_work.unrecorded_fingerprints) == (0, 0)
    metadata = metadata_of(env, run)
    assert (metadata["run_status"], metadata["incomplete_reason"]) == (
        "incomplete",
        "verifier_declined",
    )
    output = env.store.node_output(run.id, "audit")
    assert output is not None
    assert check_audit_output(output, SCRIPTS).problems == []
    assert started(env, run, "candidate-verifier") == ["candidate-verifier-1"]


@needs_node
def test_the_work_message_names_a_planned_unit_and_leaves_out_a_declined_candidate(
    env: Env,
) -> None:
    def defers_the_planned_units(messages: Sequence[BaseMessage]) -> AIMessage:
        fields = {"status": "out_of_scope", "unresolved": ["Outside the source boundary."]}
        return calls(
            ("update_unit", {"unit": "u2", "fields": fields}),
            ("update_unit", {"unit": "u3", "fields": fields}),
        )

    scripted(env, {0: (FIRST,)}, verifier=declining(FIRST))

    run = gated(
        env,
        [
            seeded_three,
            hunting("hunter-1", "0", ["u1"]),
            verify(),
            writes("architecture.md", "REPORT.md", metadata=AGENT_COMPLETE),
            stop,
            defers_the_planned_units,
            writes("REPORT.md", metadata=AGENT_COMPLETE),
        ],
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, work] = muninn_messages(env, run)
    assert "Units with no result (2)" in work
    assert "planned" in work
    assert FIRST not in work
    assert "verify_candidates" not in work
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", "verifier_declined")
    assert result.open_work is not None
    assert result.open_work.unrecorded_fingerprints == 0


def candidate_and_declined_flow(env: Env, minutes: float | None = None) -> Flow:
    data = env.flow(4, critic_rounds=2, bookkeeping="muninn").model_dump()
    data["nodes"][0]["hunters"] = "muninn"
    if minutes is not None:
        data["nodes"][0]["hunting_minutes"] = minutes
    return Flow.model_validate(data)


def hunters_one_of_which_proposes_a_candidate(
    *, declined: str | None = None
) -> Callable[[Sequence[BaseMessage]], AIMessage]:
    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        if messages[1].text.startswith(VERIFY_PROMPT):
            return declined_turn(messages)
        agent = agent_of(messages)
        if agent == declined:
            return declined_turn(messages)
        if agent == "hunter-1":
            entry = hunter_entry(unit_of(messages), "candidate", (FIRST,), agent_id=agent)
            return text(json.dumps(hunter_reply([entry], [hunter_candidate(FIRST)])))
        return covers(messages)

    return answer


def start_with_hunters(env: Env, turns: list[Turn], minutes: float | None = None) -> Run:
    env.script.main = turns
    env.script.critic = [critic_reply()]
    return env.engine().start(env.project, candidate_and_declined_flow(env, minutes))


@needs_node
def test_a_declined_hunter_comes_before_a_declined_verifier_in_the_reason(env: Env) -> None:
    env.script.sub = hunters_one_of_which_proposes_a_candidate(declined="hunter-2")

    run = start_with_hunters(env, [seeded_three, hunt(), verify(), says_complete()])

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", "hunter_declined")
    assert metadata_of(env, run)["incomplete_reason"] == "hunter_declined"
    assert muninn_messages(env, run) == [first_message(run)]


@needs_node
def test_the_hunting_time_comes_before_a_declined_verifier_in_the_reason(
    env: Env, clock: Clock
) -> None:
    def passes_the_time_and_adds_a_unit(messages: Sequence[BaseMessage]) -> AIMessage:
        clock.pass_minutes(11)
        return calls(("add_units", {"units": [new_unit_arguments(BILLING_REFS)]}))

    env.script.sub = hunters_one_of_which_proposes_a_candidate()

    run = start_with_hunters(
        env,
        [seeded_three, hunt(), verify(), passes_the_time_and_adds_a_unit, says_complete()],
        minutes=10,
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("incomplete", "hunting_time_over")
    assert metadata_of(env, run)["incomplete_reason"] == "hunting_time_over"
    assert muninn_messages(env, run) == [first_message(run)]


@needs_node
def test_an_incomplete_audit_keeps_the_reason_the_main_agent_gave_for_a_declined_candidate(
    env: Env,
) -> None:
    scripted(env, {0: (FIRST,)}, verifier=declining(FIRST))

    run = gated(
        env,
        [*hunted_one(), verify(), writes("architecture.md", "REPORT.md", metadata=OWN_INCOMPLETE)],
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert muninn_messages(env, run) == [first_message(run)]
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == (
        "incomplete",
        "no_sandbox_to_run_the_target",
    )
    assert metadata_of(env, run) == json.loads(OWN_INCOMPLETE)


@needs_node
def test_a_declined_candidate_the_main_agent_names_again_and_a_verifier_judges_stays_complete(
    env: Env,
) -> None:
    scripted(env, {0: (FIRST,)}, verifier=declining_once(FIRST))

    run = gated(
        env,
        [
            *hunted_one(),
            verify(),
            verify(fingerprints=[FIRST]),
            writes("architecture.md", "REPORT.md", metadata=AGENT_COMPLETE),
        ],
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert muninn_messages(env, run) == [first_message(run)]
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("complete", None)
    assert metadata_of(env, run) == json.loads(AGENT_COMPLETE)
    assert len(started(env, run, "candidate-verifier")) == 2
    passes_the_validators(env, run)


@needs_node
def test_a_declined_record_verifier_leaves_a_complete_audit_complete(env: Env) -> None:
    def declines_every_record_verifier(
        messages: Sequence[BaseMessage], fingerprint: str
    ) -> AIMessage:
        assert record_of(messages) == fingerprint
        return declined_turn(messages)

    scripted(env, {0: (FIRST,)}, record_verifier=declines_every_record_verifier)

    run = gated(
        env,
        [
            *hunted_one(),
            verify(),
            verify_records(),
            writes("architecture.md", "REPORT.md", metadata=AGENT_COMPLETE),
        ],
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert muninn_messages(env, run) == [first_message(run)]
    result = audit_result(env, run)
    assert (result.run_status, result.incomplete_reason) == ("complete", None)
    assert metadata_of(env, run) == json.loads(AGENT_COMPLETE)


def test_a_record_the_main_agent_writes_for_a_declined_candidate_gets_a_record_verifier(
    env: Env,
) -> None:
    scripted(env, verifier=declining(FIRST))

    run = start_verifiers(
        env, *hunted(), verify(), put_records(needs_validation_record(FIRST)), verify_records()
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert (
        reply_to(env, 3).splitlines()[0]
        == "verify_candidates: 3 verifiers ran: 2 applied, 1 declined"
    )
    second = reply_to(env, 5)
    assert second.splitlines()[0].startswith("verify_records: 3 verifiers ran"), second
    assert "did not start a verifier again" not in second
    assert FIRST in record_verifiers(env), "a candidate decline does not hold back its record"


def test_two_calls_in_one_reply_start_no_second_verifier_for_a_declined_candidate(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    count = itertools.count(1)
    original = Verifiers.verify_candidates
    saw_the_second_wait: list[bool] = []
    decides = declining(THIRD)

    @functools.wraps(original)
    def counted(self: Verifiers, *args: Any, **kwargs: Any) -> str:
        if next(count) == 2:
            entered.set()
        return original(self, *args, **kwargs)

    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        saw_the_second_wait.append(entered.wait(5))
        return decides(messages, fingerprint)

    monkeypatch.setattr(Verifiers, "verify_candidates", counted)
    scripted(env, verifier=answer)
    both: Turn = lambda messages: calls(  # noqa: E731
        ("verify_candidates", {"prompt": f"{VERIFY_PROMPT}\nCheck."}),
        ("verify_candidates", {"prompt": f"{VERIFY_PROMPT}\nCheck."}),
    )

    run = start_verifiers(env, *hunted(), both, max_subagents=4)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert saw_the_second_wait
    assert all(saw_the_second_wait), "a verifier waited in vain for the second call"
    replies = sorted(reply.text for reply in tool_outputs(env.requests("main")[3].messages)[-2:])
    assert [reply.splitlines()[0] for reply in replies] == [
        "verify_candidates: 3 verifiers ran: 2 applied, 1 declined",
        NO_VERIFIER_RAN,
    ]
    assert replies[1].splitlines()[1] == left_out(1, THIRD)
    assert len(started(env, run, "candidate-verifier")) == 3, "the declined candidate got one"


@needs_node
def test_the_work_message_asks_for_the_default_call_for_the_candidates_it_lists(
    env: Env,
) -> None:
    scripted(env, verifier=declining(FIRST))

    run = gated(
        env,
        [
            *hunted(),
            verify(fingerprints=[FIRST]),
            writes("architecture.md", "REPORT.md", metadata=AGENT_COMPLETE),
            stop,
            verify(),
            writes("REPORT.md", metadata=AGENT_COMPLETE),
        ],
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, work] = muninn_messages(env, run)
    assert SECOND in work
    assert THIRD in work
    assert FIRST not in work
    assert NEW_STEP in work
    assert "Validate each fingerprint with no record" not in work


def test_a_decline_is_remembered_when_another_verifier_of_the_call_raises_an_error(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = Replies.keep
    asked_for_the_third: list[str] = []
    decides = declining(THIRD)

    def keep_or_fail(self: Replies, agent_id: str, text: str) -> str:
        if agent_id == "candidate-verifier-2":
            raise OSError("the disk is full")
        return original(self, agent_id, text)

    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        if fingerprint == THIRD:
            asked_for_the_third.append(fingerprint)
        return decides(messages, fingerprint)

    monkeypatch.setattr(Replies, "keep", keep_or_fail)
    scripted(env, verifier=answer)

    run = start_verifiers(env, *hunted(), verify(), verify())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert reply_to(env, 3).startswith("error:")
    assert left_out(1, THIRD) in reply_to(env, 4).splitlines()
    assert asked_for_the_third == [THIRD], "the declined candidate got no second verifier"
