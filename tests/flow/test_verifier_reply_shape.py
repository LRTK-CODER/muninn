import json
from collections.abc import Sequence
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from test_running_audit_nodes import (
    Env,
    Turn,
    calls,
    spawn,
    tool_outputs,
)
from test_running_audit_nodes import env as running_env  # noqa: F401
from test_verifier_tools import (
    FIRST,
    SECOND,
    THIRD,
    TITLE,
    Answer,
    candidate_of,
    hunted,
    hunter_json,
    record_of,
    recorded,
    records_of,
    replacing,
    replies_by_send_back,
    reply_to,
    says_verified,
    scripted,
    start,
    summary_lines,
    verdict_record,
    verdict_text,
    verify,
    verify_records,
)

from audit_fixtures import (
    candidate_verdict,
    confirmed_record,
    needs_validation_record,
    source_point,
)
from fakes import text
from muninn.core.models import Run, RunStatus

SHAPE_OF_A_CANDIDATE_VERIFIER = (
    '{"decision": "confirmed|needs_validation|rejected", "record": {...}}'
)
SHAPE_HEADING = "muninn adds the shape of your reply:"


@pytest.fixture
def env(running_env: Env) -> Env:  # noqa: F811
    return running_env


def human_texts(messages: Sequence[BaseMessage]) -> list[str]:
    return [message.text for message in messages if isinstance(message, HumanMessage)]


def verifier_of(env: Env, role: str, fingerprint: str) -> list[str]:
    """The messages the verifier of this fingerprint received, in order: its first message and each
    message muninn sent back."""
    finder = candidate_of if role == "general" else record_of
    longest: list[str] = []
    for request in env.requests(role):
        if request.messages[1].text.startswith("HUNT"):
            continue
        if finder(request.messages) == fingerprint:
            texts = human_texts(request.messages)
            longest = max(longest, texts, key=len)
    return longest


def verifier_record(run: Run, env: Env, prefix: str) -> Any:
    [mine] = [
        sub
        for sub in env.store.list_subagents(run.id, "audit")
        if (sub.agent_id or "").startswith(prefix)
    ]
    return mine


def bare_record(fingerprint: str) -> str:
    return json.dumps({**needs_validation_record(fingerprint), "title": TITLE})


def refused_by_the_validator(fingerprint: str) -> str:
    record = {**needs_validation_record(fingerprint), "trace": [source_point("source")]}
    return json.dumps(candidate_verdict("needs_validation", record))


def fixed_after(*wrong: str) -> Answer:
    """Replies of a candidate verifier: each wrong reply in turn, then a right one."""

    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        sent_back = len(human_texts(messages)) - 1
        if sent_back < len(wrong):
            return text(wrong[sent_back].replace("FINGERPRINT", fingerprint))
        return text(verdict_text(fingerprint))

    return answer


def record_fixed_after(*wrong: str) -> Answer:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        sent_back = len(human_texts(messages)) - 1
        if sent_back < len(wrong):
            return text(wrong[sent_back].replace("FINGERPRINT", fingerprint))
        return says_verified(messages, fingerprint)

    return answer


def test_the_message_of_each_candidate_verifier_ends_with_the_shape_of_its_reply(
    env: Env,
) -> None:
    scripted(env)

    run = start(env, *hunted(), verify())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    for fingerprint in (FIRST, SECOND, THIRD):
        [message] = verifier_of(env, "general", fingerprint)
        material, _, shape = message.partition(SHAPE_HEADING)
        assert f"muninn adds the material of the candidate {fingerprint}." in material, message
        assert shape, "the message has no shape of the reply after the material"
        assert SHAPE_OF_A_CANDIDATE_VERIFIER in shape
        assert "exactly one JSON object" in shape
        assert fingerprint in shape
        for decision in ("confirmed", "needs_validation", "rejected"):
            assert decision in shape
        assert "refuses a confirmed record" in shape
        assert "no code runs" in shape
        assert message.endswith(shape)


def test_the_message_of_each_record_verifier_ends_with_the_shape_of_its_reply(env: Env) -> None:
    scripted(env)

    run = start(env, *recorded(), verify_records())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    for fingerprint in (FIRST, SECOND):
        [message] = verifier_of(env, "research", fingerprint)
        material, _, shape = message.partition(SHAPE_HEADING)
        assert f"the record {fingerprint} of findings.json" in material, message
        assert json.dumps({"decision": "verified", "fingerprint": fingerprint}) in shape
        assert '{"decision": "replace", "reason": "...", "record": {...}}' in shape
        assert "exactly one JSON object" in shape
        assert message.endswith(shape)


@pytest.mark.parametrize(
    ("wrong", "reason"),
    [
        ('"verified"', "does not read as a candidate verifier's"),
        ("BARE", "does not read as a candidate verifier's"),
        ('{"decision": "verified", "fingerprint": "FINGERPRINT"}', "candidate verifier's"),
    ],
    ids=["a JSON string", "a bare record", "the reply of a record verifier"],
)
def test_a_candidate_reply_of_another_shape_goes_back_with_the_reason_and_the_shape(
    env: Env, wrong: str, reason: str
) -> None:
    answer = fixed_after(wrong if wrong != "BARE" else bare_record("FINGERPRINT"))
    scripted(env, verifier=answer)

    run = start(env, *hunted(), verify(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [first, sent_back] = verifier_of(env, "general", FIRST)
    assert reason in sent_back
    assert SHAPE_OF_A_CANDIDATE_VERIFIER in sent_back
    assert FIRST in sent_back
    assert sent_back != first
    mine = verifier_record(run, env, "candidate-verifier")
    assert (mine.send_backs, mine.model_calls) == (1, 2)
    assert records_of(env, run)[FIRST]["title"] == TITLE
    lines = summary_lines(reply_to(env, 3))
    assert lines[FIRST][3] == "applied"


def test_a_candidate_reply_the_validator_refuses_goes_back_with_the_validators_text(
    env: Env,
) -> None:
    scripted(env, verifier=fixed_after(refused_by_the_validator("FINGERPRINT")))

    run = start(env, *hunted(), verify(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, sent_back] = verifier_of(env, "general", FIRST)
    assert 'invalid value "source"' in sent_back
    assert SHAPE_OF_A_CANDIDATE_VERIFIER in sent_back
    assert records_of(env, run)[FIRST]["title"] == TITLE
    assert summary_lines(reply_to(env, 3))[FIRST][3] == "applied"


def test_a_confirmed_candidate_reply_goes_back_with_the_reason_the_ledger_gives(
    env: Env,
) -> None:
    confirmed = json.dumps(candidate_verdict("confirmed", confirmed_record(FIRST)))
    scripted(env, verifier=fixed_after(confirmed))

    run = start(env, *hunted(), verify(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, sent_back] = verifier_of(env, "general", FIRST)
    assert "confirmed" in sent_back
    assert "muninn" in sent_back
    assert records_of(env, run)[FIRST]["verdict"] == "needs_validation"


@pytest.mark.parametrize(
    ("wrong", "reason"),
    [
        ('"verified"', "does not read as a record verifier's"),
        ("BARE", "does not read as a record verifier's"),
        (
            '{"decision": "replace", "reason": "wrong title"}',
            "no record that is an object with a fingerprint",
        ),
        ('{"decision": "verified"}', "no fingerprint of it"),
    ],
    ids=[
        "a JSON string",
        "a bare record",
        "replace with no record",
        "verified with no fingerprint",
    ],
)
def test_a_record_reply_of_another_shape_goes_back_with_the_reason_and_the_shape(
    env: Env, wrong: str, reason: str
) -> None:
    answer = record_fixed_after(wrong if wrong != "BARE" else bare_record("FINGERPRINT"))
    scripted(env, record_verifier=answer)

    run = start(env, *recorded(), verify_records(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, sent_back] = verifier_of(env, "research", FIRST)
    assert reason in sent_back
    assert json.dumps({"decision": "verified", "fingerprint": FIRST}) in sent_back
    mine = verifier_record(run, env, "record-verifier")
    assert (mine.send_backs, mine.model_calls) == (1, 2)
    lines = summary_lines(reply_to(env, 4))
    assert lines[FIRST][3] == "verified, nothing to change"


def test_a_second_reply_that_is_a_right_replacement_is_reported_as_a_replacement(
    env: Env,
) -> None:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        if len(human_texts(messages)) == 1:
            return text(bare_record(fingerprint))
        return replacing(fingerprint)

    scripted(env, record_verifier=answer)

    run = start(env, *recorded(), verify_records(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == "verify_records: 1 verifier ran: 1 replacement"
    assert "not applied, replacement: The title is wrong." in summary_lines(reply)[FIRST][3]


def test_the_send_backs_for_the_shape_and_for_json_are_the_same_two(env: Env) -> None:
    scripted(
        env,
        verifier=fixed_after("It looks real to me.", '"verified"'),
    )

    run = start(env, *hunted(), verify(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    mine = verifier_record(run, env, "candidate-verifier")
    assert (mine.send_backs, mine.model_calls) == (2, 3)
    assert "not valid JSON" in verifier_of(env, "general", FIRST)[1]
    assert "does not read as a candidate verifier's" in verifier_of(env, "general", FIRST)[2]
    assert summary_lines(reply_to(env, 3))[FIRST][3] == "applied"


def test_a_candidate_reply_still_of_another_shape_after_two_send_backs_is_reported(
    env: Env,
) -> None:
    scripted(env, verifier=replies_by_send_back('"verified"'))

    run = start(env, *hunted(), verify(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert verifier_record(run, env, "candidate-verifier").send_backs == 2
    reply = reply_to(env, 3)
    assert reply.splitlines()[0] == "verify_candidates: 1 verifier ran: 1 unreadable"
    assert "not applied, unreadable: the reply does not read as a candidate verifier's" in reply
    assert FIRST not in records_of(env, run)
    assert f"call verify_candidates again with only: {FIRST}" in reply


def test_a_candidate_reply_the_ledger_still_refuses_after_two_send_backs_is_reported(
    env: Env,
) -> None:
    scripted(
        env, verifier=lambda messages, fingerprint: text(refused_by_the_validator(fingerprint))
    )

    run = start(env, *hunted(), verify(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert verifier_record(run, env, "candidate-verifier").send_backs == 2
    reply = reply_to(env, 3)
    assert reply.splitlines()[0] == "verify_candidates: 1 verifier ran: 1 refused"
    assert "not applied, refused: " in reply
    assert 'invalid value "source"' in reply
    assert FIRST not in records_of(env, run)


def test_a_record_reply_still_of_another_shape_after_two_send_backs_is_reported(
    env: Env,
) -> None:
    scripted(env, record_verifier=lambda messages, fingerprint: text(bare_record(fingerprint)))

    run = start(env, *recorded(), verify_records(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert verifier_record(run, env, "record-verifier").send_backs == 2
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == "verify_records: 1 verifier ran: 1 unreadable"
    assert "does not read as a record verifier's" in reply


def test_a_reply_about_another_fingerprint_is_not_sent_back_by_either_tool(env: Env) -> None:
    def other_candidate(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        return text(verdict_text(THIRD))

    def other_record(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        return says_verified(messages, THIRD)

    scripted(env, verifier=other_candidate, record_verifier=other_record)

    run = start(
        env, *recorded(), verify(fingerprints=[FIRST]), verify_records(fingerprints=[FIRST])
    )

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    for prefix in ("candidate-verifier", "record-verifier"):
        mine = verifier_record(run, env, prefix)
        assert (mine.send_backs, mine.model_calls) == (0, 1), prefix
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == "verify_candidates: 1 verifier ran: 1 other fingerprint"
    assert f"not applied, the reply is about {THIRD}" in reply
    assert "1 other fingerprint" in reply_to(env, 5)


def test_a_sub_agent_that_spawn_subagent_starts_gets_no_shape_and_no_send_back(
    env: Env,
) -> None:
    def answer(messages: Sequence[BaseMessage]) -> AIMessage:
        if messages[1].text.startswith("HUNT"):
            return text(hunter_json("hunter-1", {0: (FIRST,), 1: (SECOND,), 2: (THIRD,)}))
        return text('"verified"')

    env.script.sub = answer
    start_one: Turn = lambda messages: calls(  # noqa: E731
        spawn("CHECK this record", role="general", agent_id="checker-1")
    )

    run = start(env, *hunted(), start_one)

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [asked] = [
        request.messages
        for request in env.requests("general")
        if "CHECK this" in request.messages[1].text
    ]
    assert SHAPE_HEADING not in asked[1].text
    assert len(human_texts(asked)) == 1
    mine = verifier_record(run, env, "checker")
    assert (mine.send_backs, mine.model_calls) == (0, 1)
    assert tool_outputs(env.requests("main")[3].messages)[-1].text == '"verified"'


def not_lists(fingerprint: str) -> str:
    record = {**verdict_record(fingerprint), "trace": True, "evidence": "none"}
    return json.dumps(candidate_verdict("needs_validation", record))


def test_a_candidate_reply_whose_trace_is_not_a_list_goes_back_and_the_others_are_applied(
    env: Env,
) -> None:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        if fingerprint == FIRST:
            return fixed_after(not_lists("FINGERPRINT"))(messages, fingerprint)
        return text(verdict_text(fingerprint))

    scripted(env, verifier=answer)

    run = start(env, *hunted(), verify())

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, sent_back] = verifier_of(env, "general", FIRST)
    assert "muninn checked your reply, and it cannot be used" in sent_back
    assert SHAPE_OF_A_CANDIDATE_VERIFIER in sent_back
    [mine] = [
        sub
        for sub in env.store.list_subagents(run.id, "audit")
        if (sub.agent_id or "").startswith("candidate-verifier") and sub.send_backs
    ]
    assert (mine.send_backs, mine.model_calls) == (1, 2)
    lines = summary_lines(reply_to(env, 3))
    assert [lines[fingerprint][3] for fingerprint in (FIRST, SECOND, THIRD)] == ["applied"] * 3
    assert sorted(records_of(env, run)) == sorted([FIRST, SECOND, THIRD])


def replace_text(fingerprint: str, **changes: Any) -> str:
    reply = {
        "decision": "replace",
        "reason": "The title is wrong.",
        "record": {**needs_validation_record(fingerprint), "title": "REPLACED-TITLE"},
        **changes,
    }
    return json.dumps({name: value for name, value in reply.items() if value is not None})


@pytest.mark.parametrize(
    ("wrong", "reason"),
    [
        (replace_text("FINGERPRINT", reason=None), "needs a reason"),
        (replace_text("FINGERPRINT", reason="  "), "needs a reason"),
        (replace_text("FINGERPRINT", reason=7), "needs a reason"),
        (
            replace_text("FINGERPRINT", record={"fingerprint": "FINGERPRINT"}),
            "does not pass the skill's",
        ),
    ],
    ids=["no reason", "a blank reason", "a reason that is no string", "a record of a fingerprint"],
)
def test_a_replacement_that_could_not_be_applied_goes_back_to_its_record_verifier(
    env: Env, wrong: str, reason: str
) -> None:
    def answer(messages: Sequence[BaseMessage], fingerprint: str) -> AIMessage:
        if len(human_texts(messages)) == 1:
            return text(wrong.replace("FINGERPRINT", fingerprint))
        return replacing(fingerprint)

    scripted(env, record_verifier=answer)

    run = start(env, *recorded(), verify_records(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    [_, sent_back] = verifier_of(env, "research", FIRST)
    assert reason in sent_back
    assert json.dumps({"decision": "verified", "fingerprint": FIRST}) in sent_back
    assert (verifier_record(run, env, "record-verifier").send_backs) == 1
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == "verify_records: 1 verifier ran: 1 replacement"
    assert "not applied, replacement: The title is wrong." in summary_lines(reply)[FIRST][3]


@pytest.mark.parametrize(
    ("wrong", "reason"),
    [
        (replace_text("FINGERPRINT", reason=None), "needs a reason"),
        (
            replace_text("FINGERPRINT", record={"fingerprint": "FINGERPRINT"}),
            "does not pass the skill's",
        ),
    ],
    ids=["no reason", "a record of a fingerprint"],
)
def test_a_replacement_that_stays_wrong_after_two_send_backs_is_not_reported_as_one(
    env: Env, wrong: str, reason: str
) -> None:
    scripted(
        env,
        record_verifier=lambda messages, fingerprint: text(
            wrong.replace("FINGERPRINT", fingerprint)
        ),
    )

    run = start(env, *recorded(), verify_records(fingerprints=[FIRST]))

    assert run.status is RunStatus.SUCCEEDED, run.stop_reason
    assert verifier_record(run, env, "record-verifier").send_backs == 2
    reply = reply_to(env, 4)
    assert reply.splitlines()[0] == "verify_records: 1 verifier ran: 1 refused"
    assert reason in summary_lines(reply)[FIRST][3]
    assert summary_lines(reply)[FIRST][3].startswith("not applied, refused: ")
    assert "replacement" not in reply.splitlines()[0]
    assert f"call verify_records again with only: {FIRST}" in reply
