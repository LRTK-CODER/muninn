import re
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from typer.testing import CliRunner, Result

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import ScriptedChatModel, provider_for, text, tool_call
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.errors import ModelCallError
from muninn.core.models import RunStatus
from muninn.core.results import RESULT_SCHEMAS

runner = CliRunner()

QUESTION = "Why is /users/v1 marked authenticated?"
ANSWER = "Because token_required guards it."


@pytest.fixture(autouse=True)
def _demo_schemas(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, schema in SCHEMAS.items():
        monkeypatch.setitem(RESULT_SCHEMAS, name, schema)


@pytest.fixture
def store(muninn_home: Path, tmp_path: Path) -> LocalRunStore:
    store = LocalRunStore(muninn_home)
    create_project(store, tmp_path)
    return store


@pytest.fixture
def model() -> ScriptedChatModel:
    return demo_model()


@pytest.fixture
def old_run(store: LocalRunStore, model: ScriptedChatModel, tmp_path: Path) -> str:
    flow = write_flow(tmp_path / "flow")
    started = runner.invoke(
        app,
        ["run", "start", "demo", "--flow", str(flow)],
        obj={"model_provider": provider_for(model)},
    )
    assert started.exit_code == 0, started.output
    [run] = store.list_runs()
    return run.id


def answers_with(model: ScriptedChatModel, *replies: AIMessage) -> None:
    queue = list(replies)

    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        return queue.pop(0)

    model.respond = respond
    model.calls.clear()


def chat(model: ScriptedChatModel, *args: str) -> Result:
    return runner.invoke(app, ["node", "chat", *args], obj={"model_provider": provider_for(model)})


def new_run_id(result: Result) -> str:
    match = re.search(r"New run (\d{8}-\d{6}-[0-9a-f]{4}): chat with", result.stderr)
    assert match, result.stderr
    return match.group(1)


def test_the_answer_is_all_that_goes_to_standard_output(
    store: LocalRunStore, model: ScriptedChatModel, old_run: str
) -> None:
    answers_with(model, text(ANSWER))

    result = chat(model, old_run, "auth", "--message", QUESTION)

    assert result.exit_code == 0, result.stderr
    assert result.stdout == ANSWER + "\n"
    new = new_run_id(result)
    assert f"New run {new}: chat with auth of {old_run}" in result.stderr
    assert "auth" in result.stderr
    assert store.get_run(new).status is RunStatus.SUCCEEDED
    assert store.get_run(new).note == f"chat with auth of {old_run}"
    assert model.calls == ["AUTH"]


def test_a_second_question_goes_to_the_run_the_first_one_made(
    store: LocalRunStore, model: ScriptedChatModel, old_run: str
) -> None:
    answers_with(model, text(ANSWER))
    first = new_run_id(chat(model, old_run, "auth", "--message", QUESTION))
    answers_with(model, text("Yes."))

    second = chat(model, first, "auth", "--message", "Only that guard?")

    assert second.exit_code == 0, second.stderr
    assert second.stdout == "Yes.\n"
    assert len(store.list_runs()) == 3


def test_a_failed_exchange_exits_1_and_prints_no_answer(
    store: LocalRunStore, model: ScriptedChatModel, old_run: str
) -> None:
    model.failing = {"AUTH"}

    result = chat(model, old_run, "auth", "--message", QUESTION)

    assert result.exit_code == 1
    assert result.stdout == ""
    new = new_run_id(result)
    assert store.get_run(new).status is RunStatus.FAILED
    assert "model unavailable for AUTH" in result.stderr
    assert "resume" not in result.stderr.lower()


REFUSAL = "I can't help with that."


def refused() -> AIMessage:
    return AIMessage(
        content=[{"type": "refusal", "refusal": REFUSAL}],
        usage_metadata={"input_tokens": 100, "output_tokens": 5, "total_tokens": 105},
    )


def test_a_reply_without_answer_text_is_not_reported_as_an_answer(
    store: LocalRunStore, model: ScriptedChatModel, old_run: str
) -> None:
    answers_with(model, refused())

    result = chat(model, old_run, "auth", "--message", QUESTION)

    assert result.exit_code != 0 or result.stdout.strip() != ""


def test_a_reply_with_nothing_in_it_fails_the_run_and_says_so(
    store: LocalRunStore, model: ScriptedChatModel, old_run: str
) -> None:
    answers_with(model, text("  "))

    result = chat(model, old_run, "auth", "--message", QUESTION)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "the model gave no answer text" in result.stderr
    assert store.get_run(new_run_id(result)).status is RunStatus.FAILED


def test_a_refusal_fails_the_run_and_the_reason_holds_its_text(
    store: LocalRunStore, model: ScriptedChatModel, old_run: str
) -> None:
    answers_with(model, refused())

    result = chat(model, old_run, "auth", "--message", QUESTION)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert f"the model refused to answer: {REFUSAL}" in result.stderr
    assert store.get_run(new_run_id(result)).status is RunStatus.FAILED


def test_a_refusal_in_the_reply_is_not_lost(
    store: LocalRunStore, model: ScriptedChatModel, old_run: str
) -> None:
    answers_with(model, refused())

    result = chat(model, old_run, "auth", "--message", QUESTION)

    new = new_run_id(result)
    stored = " ".join(str(line["content"]) for line in store.read_messages(new, "auth"))
    assert REFUSAL in result.stdout + result.stderr + stored


ESCAPE = "\x1bc\x07"


def raises(error: Exception) -> Callable[[Sequence[BaseMessage]], AIMessage]:
    def respond(messages: Sequence[BaseMessage]) -> AIMessage:
        raise error

    return respond


@pytest.mark.parametrize("trouble", ["refusal", "provider error"])
def test_a_control_character_in_the_reason_of_a_failed_chat_is_written_out(
    store: LocalRunStore, model: ScriptedChatModel, old_run: str, trouble: str
) -> None:
    if trouble == "refusal":
        reply = AIMessage(content=[{"type": "refusal", "refusal": f"no {ESCAPE} thanks"}])
        answers_with(model, reply)
    else:
        model.respond = raises(ModelCallError(f"provider said {ESCAPE}"))

    result = chat(model, old_run, "auth", "--message", QUESTION)

    assert result.exit_code == 1
    assert "\x1b" not in result.stderr
    assert "\x07" not in result.stderr
    assert "\\x1bc\\x07" in result.stderr


def test_a_reached_budget_exits_130_before_the_next_call(
    store: LocalRunStore, model: ScriptedChatModel, old_run: str
) -> None:
    answers_with(model, tool_call("grep", {"pattern": "def"}, "q1"), text(ANSWER))

    result = chat(model, old_run, "auth", "--message", QUESTION, "--budget", "0.00001")

    assert result.exit_code == 130
    assert result.stdout == ""
    assert "budget of $0.00001 reached" in result.stderr
    assert model.calls == ["AUTH"]
    assert store.get_run(new_run_id(result)).status is RunStatus.STOPPED


@pytest.mark.parametrize(
    ("args", "complaint"),
    [
        (["nope", "--message", QUESTION], "no node 'nope'"),
        (["auth", "--message", "  "], "message"),
    ],
)
def test_a_refusal_prints_an_error_and_makes_no_run(
    store: LocalRunStore,
    model: ScriptedChatModel,
    old_run: str,
    args: list[str],
    complaint: str,
) -> None:
    answers_with(model)

    result = chat(model, old_run, *args)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "error: " in result.stderr
    assert complaint in result.stderr
    assert [run.id for run in store.list_runs()] == [old_run]
    assert model.calls == []


def test_a_run_that_does_not_exist_is_an_error(model: ScriptedChatModel) -> None:
    result = chat(model, "20260101-000000-abcd", "auth", "--message", QUESTION)

    assert result.exit_code == 1
    assert "does not exist" in result.stderr


def test_the_message_is_required(model: ScriptedChatModel, old_run: str) -> None:
    result = chat(model, old_run, "auth")

    assert result.exit_code == 2
    assert "--message" in result.stderr
