import re
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar, Self

import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from typer.testing import CliRunner, Result

from demo import SCHEMAS, create_project, demo_model, write_flow
from fakes import ScriptedChatModel, provider_for, text
from muninn.adapters.run_store import LocalRunStore
from muninn.cli.app import app
from muninn.core.models import ChatKind, JsonObject, NodeStatus, RunStatus, chat_mark
from muninn.core.pricing import TokenUsage
from muninn.core.results import RESULT_SCHEMAS, NodeResult
from sample_prices import sample_price

runner = CliRunner()

INFORMATION = "The books endpoint is public: it has no login at all."
NOTED = "Understood, /books/v1 is public."
RESULT_AGAIN = (
    "Give the result of this node again as the structured answer. Take into account what the "
    "person told you. Give the full result, not only the entries that changed."
)
NOTICE_SAVED = "muninn saved your last structured answer"
ESCAPE = "\x1bc\x07"


class Looking(NodeResult):
    name: ClassVar[str] = "looking"
    version: ClassVar[int] = 1

    text: str

    def second_look_question(
        self, earlier: Mapping[str, JsonObject], read_files: Collection[str]
    ) -> str | None:
        return "LOOK AGAIN at the files."

    def with_second_look(self, later: Self) -> Self:
        return type(self)(text=f"{self.text}+{later.text}")


@pytest.fixture(autouse=True)
def _demo_schemas(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, schema in {**SCHEMAS, "looking": Looking}.items():
        monkeypatch.setitem(RESULT_SCHEMAS, name, schema)


def endpoint(path: str, line: int = 1, access: str = "authenticated") -> dict[str, Any]:
    return {
        "method": "GET",
        "path": path,
        "access": access,
        "reason": "token_required guards it" if access == "authenticated" else "no guard",
        "found_by": "agent",
        "evidence": [{"file": "api_views/users.py", "line": line}],
    }


USERS = endpoint("/users/v1", 1)
BOOKS = endpoint("/books/v1", 3)
BOOKS_PUBLIC = endpoint("/books/v1", 3, "public")


def given(*endpoints: dict[str, Any]) -> dict[str, Any]:
    return {"endpoints": list(endpoints)}


class Script:
    """The scripted model of the demo flow, with queues for what the `auth` node does next."""

    def __init__(self, model: ScriptedChatModel) -> None:
        self.replies: list[AIMessage | BaseException] = []
        self.results: list[dict[str, Any] | BaseException] = []
        self.structured: list[list[BaseMessage]] = []
        respond, answer = model.respond, model.answer

        def scripted_respond(messages: Sequence[BaseMessage]) -> AIMessage:
            if messages[0].text == "AUTH" and self.replies:
                reply = self.replies.pop(0)
                if isinstance(reply, BaseException):
                    raise reply
                return reply
            return respond(messages)

        def scripted_answer(messages: Sequence[BaseMessage]) -> dict[str, Any]:
            self.structured.append(list(messages))
            if messages[0].text == "AUTH" and self.results:
                result = self.results.pop(0)
                if isinstance(result, BaseException):
                    raise result
                return result
            return answer(messages)

        model.respond, model.answer = scripted_respond, scripted_answer


@pytest.fixture
def store(muninn_home: Path, tmp_path: Path) -> LocalRunStore:
    store = LocalRunStore(muninn_home)
    create_project(store, tmp_path)
    return store


@pytest.fixture
def model() -> ScriptedChatModel:
    return demo_model()


@pytest.fixture
def script(model: ScriptedChatModel) -> Script:
    return Script(model)


@pytest.fixture
def old_run(store: LocalRunStore, model: ScriptedChatModel, script: Script, tmp_path: Path) -> str:
    script.results = [given(USERS, BOOKS)]
    flow = write_flow(tmp_path / "flow")
    started = runner.invoke(
        app,
        ["run", "start", "demo", "--flow", str(flow)],
        obj={"model_provider": provider_for(model)},
    )
    assert started.exit_code == 0, started.output
    [run] = store.list_runs()
    model.calls.clear()
    script.structured.clear()
    return run.id


def tell(model: ScriptedChatModel, *args: str) -> Result:
    return runner.invoke(
        app,
        ["node", "chat", *args, "--update"],
        obj={"model_provider": provider_for(model)},
    )


def resume(model: ScriptedChatModel, run_id: str, *args: str) -> Result:
    return runner.invoke(
        app, ["run", "resume", run_id, *args], obj={"model_provider": provider_for(model)}
    )


def new_run_id(result: Result) -> str:
    match = re.search(r"New run (\d{8}-\d{6}-[0-9a-f]{4}): update by chat with", result.stderr)
    assert match, result.stderr
    return match.group(1)


def row(store: LocalRunStore, run_id: str, node_id: str) -> Any:
    return next(r for r in store.list_node_runs(run_id) if r.node_id == node_id)


def files_of(home: Path, run_id: str) -> dict[str, bytes]:
    root = home / "projects" / "demo" / "runs" / run_id
    return {
        str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()
    }


def record_of(store: LocalRunStore, run_id: str) -> dict[str, Any]:
    nodes = store.list_node_runs(run_id)
    return {
        "run": store.get_run(run_id),
        "rows": nodes,
        "results": {n.node_id: store.read_node_result(run_id, n.node_id) for n in nodes},
        "messages": {n.node_id: store.read_messages(run_id, n.node_id) for n in nodes},
    }


def test_the_new_result_is_saved_and_the_later_node_runs_again_and_receives_it(
    store: LocalRunStore, model: ScriptedChatModel, script: Script, old_run: str
) -> None:
    before = row(store, old_run, "auth")
    script.replies = [text(NOTED)]
    script.results = [given(USERS)]

    result = tell(model, old_run, "auth", "--message", INFORMATION)

    assert result.exit_code == 0, result.stderr
    assert result.stdout == NOTED + "\n"
    new = new_run_id(result)
    assert f"New run {new}: update by chat with auth of {old_run}" in result.stderr
    assert store.get_run(new).status is RunStatus.SUCCEEDED
    assert store.get_run(new).note == f"update by chat with auth of {old_run}"
    assert model.calls == ["AUTH", "AUTH", "REPORT", "REPORT"]
    assert store.read_node_result(new, "auth") == {"schema": "endpoint-auth/1", **given(USERS)}
    assert store.read_node_issues(new, "auth") == []
    assert store.read_node_result(new, "list") == store.read_node_result(old_run, "list")
    assert store.read_node_result(new, "report") == {
        "schema": "summary/1",
        "text": "1 endpoint reviewed",
    }
    [report_input] = [m for m in script.structured if m[0].text == "REPORT"]
    assert "/users/v1" in report_input[1].text
    assert "/books/v1" not in report_input[1].text
    assert [row(store, new, n).status for n in ("list", "auth", "report")] == [
        NodeStatus.SUCCEEDED
    ] * 3
    assert row(store, new, "report").run_id == new
    after = row(store, new, "auth")
    assert after.input_tokens == before.input_tokens + 107
    assert after.output_tokens == before.output_tokens + 8
    assert after.tool_calls == before.tool_calls
    assert after.cost_usd is not None
    assert before.cost_usd is not None
    spent = sample_price("scripted").cost(TokenUsage(100, 0, 5)) + sample_price("scripted").cost(
        TokenUsage(7, 0, 3)
    )
    assert after.cost_usd == pytest.approx(before.cost_usd + spent)
    assert "auth succeeded" in result.stderr
    assert "report succeeded" in result.stderr


def test_the_stored_conversation_holds_the_notice_the_message_the_answer_and_the_ask_for_the_result(
    store: LocalRunStore, model: ScriptedChatModel, script: Script, old_run: str
) -> None:
    old_lines = store.read_messages(old_run, "auth")
    script.replies = [text(NOTED)]
    script.results = [given(USERS)]

    new = new_run_id(tell(model, old_run, "auth", "--message", INFORMATION))

    lines = store.read_messages(new, "auth")
    assert lines[: len(old_lines)] == old_lines
    added = lines[len(old_lines) :]
    assert [line["role"] for line in added] == [
        "muninn",
        "user",
        "assistant",
        "muninn",
        "assistant",
    ]
    assert NOTICE_SAVED in added[0]["content"]
    assert (added[1]["content"], added[2]["content"]) == (INFORMATION, NOTED)
    assert added[3]["content"] == RESULT_AGAIN
    [structured] = [m for m in script.structured if m[0].text == "AUTH"]
    assert isinstance(structured[-1], HumanMessage)
    assert structured[-1].text == RESULT_AGAIN
    assert INFORMATION in [m.text for m in structured]


def test_the_old_run_is_unchanged_down_to_its_files_and_rows(
    store: LocalRunStore, model: ScriptedChatModel, script: Script, old_run: str, muninn_home: Path
) -> None:
    record, files = record_of(store, old_run), files_of(muninn_home, old_run)
    script.replies = [text(NOTED)]
    script.results = [given(USERS)]

    assert tell(model, old_run, "auth", "--message", INFORMATION).exit_code == 0

    assert record_of(store, old_run) == record
    assert files_of(muninn_home, old_run) == files


def test_an_entry_the_model_removes_after_the_message_stays_removed(
    store: LocalRunStore, model: ScriptedChatModel, script: Script, old_run: str
) -> None:
    assert [e["path"] for e in (store.read_node_result(old_run, "auth") or {})["endpoints"]] == [
        "/users/v1",
        "/books/v1",
    ]
    script.replies = [text(NOTED)]
    script.results = [given(USERS)]

    new = new_run_id(tell(model, old_run, "auth", "--message", INFORMATION))

    saved = store.read_node_result(new, "auth")
    assert saved is not None
    assert [e["path"] for e in saved["endpoints"]] == ["/users/v1"]


def test_an_entry_the_model_removes_stays_removed_when_a_review_round_follows(
    store: LocalRunStore, model: ScriptedChatModel, script: Script, old_run: str
) -> None:
    script.replies = [text(NOTED)]
    script.results = [given(endpoint("/users/v1", 99)), given(USERS)]

    result = tell(model, old_run, "auth", "--message", INFORMATION)

    assert result.exit_code == 0, result.stderr
    new = new_run_id(result)
    assert model.calls == ["AUTH", "AUTH", "AUTH", "REPORT", "REPORT"]
    saved = store.read_node_result(new, "auth")
    assert saved is not None
    assert [e["path"] for e in saved["endpoints"]] == ["/users/v1"]
    assert store.read_node_issues(new, "auth") == []
    review = script.structured[-2][-1]
    assert isinstance(review, ToolMessage | HumanMessage)
    assert "muninn checked the result against the project source" in review.text


def test_an_entry_the_model_removes_stays_removed_when_a_review_round_leaves_issues(
    store: LocalRunStore, model: ScriptedChatModel, script: Script, old_run: str
) -> None:
    script.replies = [text(NOTED)]
    script.results = [given(endpoint("/users/v1", 99))] * 3

    result = tell(model, old_run, "auth", "--message", INFORMATION)

    assert result.exit_code == 0, result.stderr
    new = new_run_id(result)
    saved = store.read_node_result(new, "auth")
    assert saved is not None
    assert [e["path"] for e in saved["endpoints"]] == ["/users/v1"]
    [issue] = store.read_node_issues(new, "auth")
    assert "99" in issue["message"]
    assert "muninn's checks still found these issues" in script.structured[-1][2].text


def test_a_result_with_an_issue_is_sent_back_and_the_corrected_one_is_saved(
    store: LocalRunStore, model: ScriptedChatModel, script: Script, old_run: str
) -> None:
    script.replies = [text(NOTED)]
    script.results = [given(endpoint("/users/v1", 99), BOOKS_PUBLIC), given(USERS, BOOKS_PUBLIC)]

    new = new_run_id(tell(model, old_run, "auth", "--message", INFORMATION))

    saved = store.read_node_result(new, "auth")
    assert saved == {"schema": "endpoint-auth/1", **given(USERS, BOOKS_PUBLIC)}
    assert model.calls == ["AUTH", "AUTH", "AUTH", "REPORT", "REPORT"]


@pytest.fixture
def looking_flow(tmp_path: Path) -> Path:
    directory = tmp_path / "looking"
    (directory / "prompts").mkdir(parents=True)
    for name in ("look", "report"):
        (directory / "prompts" / f"{name}.md").write_text(name.upper(), encoding="utf-8")
    path = directory / "flow.yaml"
    path.write_text(
        "name: looking\nmodel: codex:scripted\nnodes:\n"
        "  - id: look\n    kind: agent\n    prompt: prompts/look.md\n    output: looking\n"
        "  - id: report\n    kind: agent\n    prompt: prompts/report.md\n    output: summary\n",
        encoding="utf-8",
    )
    return path


def test_the_second_look_is_asked_on_a_first_run_and_not_when_the_node_gives_its_result_again(
    store: LocalRunStore, looking_flow: Path
) -> None:
    sent: list[list[BaseMessage]] = []
    answers = iter(["first", "second", "told"])

    def answer(messages: Sequence[BaseMessage]) -> dict[str, Any]:
        sent.append(list(messages))
        return {"text": next(answers)} if messages[0].text == "LOOK" else {"text": "done"}

    looking = ScriptedChatModel(respond=lambda messages: text("Read."), answer=answer)
    started = runner.invoke(
        app,
        ["run", "start", "demo", "--flow", str(looking_flow)],
        obj={"model_provider": provider_for(looking)},
    )
    assert started.exit_code == 0, started.output
    [old] = store.list_runs()
    assert store.read_node_result(old.id, "look") == {"schema": "looking/1", "text": "first+second"}
    assert any("LOOK AGAIN" in m.text for call in sent for m in call)
    sent.clear()
    looking.calls.clear()

    result = tell(looking, old.id, "look", "--message", INFORMATION)

    assert result.exit_code == 0, result.stderr
    new = new_run_id(result)
    assert store.read_node_result(new, "look") == {"schema": "looking/1", "text": "told"}
    assert [call[0].text for call in sent] == ["LOOK", "REPORT"]
    asked = [
        line for line in store.read_messages(old.id, "look") if "LOOK AGAIN" in line["content"]
    ]
    assert asked
    now = [line for line in store.read_messages(new, "look") if "LOOK AGAIN" in line["content"]]
    assert now == asked
    assert looking.calls == ["LOOK", "LOOK", "REPORT", "REPORT"]


FAILURES: list[tuple[str, int, RunStatus]] = [
    ("the model fails to answer the message", 1, RunStatus.FAILED),
    ("the model fails to give the result", 1, RunStatus.FAILED),
    ("the person is interrupted before the result", 130, RunStatus.STOPPED),
    ("the usage limit is reached", 130, RunStatus.STOPPED),
    ("the budget is reached before the result", 130, RunStatus.STOPPED),
]


@pytest.mark.parametrize(("trouble", "code", "status"), FAILURES)
def test_a_run_that_fails_before_the_new_result_exists_runs_no_later_node_and_cannot_be_resumed(
    store: LocalRunStore,
    model: ScriptedChatModel,
    script: Script,
    old_run: str,
    trouble: str,
    code: int,
    status: RunStatus,
) -> None:
    script.replies = [text(NOTED)]
    extra: list[str] = []
    if trouble == "the model fails to answer the message":
        script.replies = [RuntimeError("model unavailable for the answer")]
    elif trouble == "the model fails to give the result":
        script.results = [RuntimeError("model unavailable for the result")]
    elif trouble == "the person is interrupted before the result":
        script.results = [KeyboardInterrupt()]
    elif trouble == "the usage limit is reached":
        model.limited = {"AUTH"}
    else:
        extra = ["--budget", str(sample_price("scripted").cost(TokenUsage(100, 0, 5)) / 2)]
    old_record = record_of(store, old_run)

    result = tell(model, old_run, "auth", "--message", INFORMATION, *extra)

    assert result.exit_code == code, result.stderr
    new = new_run_id(result)
    assert store.get_run(new).status is status
    assert store.get_run(new).stop_reason
    assert store.read_node_result(new, "auth") is None
    assert row(store, new, "auth").status is NodeStatus.FAILED
    assert "REPORT" not in model.calls
    assert not [
        r
        for r in store.list_node_runs(new)
        if r.node_id == "report" and r.status is not NodeStatus.PENDING
    ]
    assert record_of(store, old_run) == old_record
    calls = len(model.calls)
    model.limited = set()

    refused = resume(model, new)

    assert refused.exit_code == 1
    assert "'auth'" in refused.stderr
    assert f"again from run {old_run}" in refused.stderr
    assert len(model.calls) == calls
    assert store.get_run(new).status is status
    assert store.read_node_result(new, "auth") is None


def test_the_person_message_is_in_the_conversation_of_a_run_that_failed_before_the_result(
    store: LocalRunStore, model: ScriptedChatModel, script: Script, old_run: str
) -> None:
    script.replies = [text(NOTED)]
    script.results = [RuntimeError("model unavailable for the result")]

    new = new_run_id(tell(model, old_run, "auth", "--message", INFORMATION))

    users = [m["content"] for m in store.read_messages(new, "auth") if m["role"] == "user"]
    assert users == [INFORMATION]


def trouble_in_the_checkpoint_write(
    monkeypatch: pytest.MonkeyPatch, number: int, trouble: BaseException, *, when: str
) -> Callable[[], None]:
    put = SqliteSaver.put
    writes: list[str] = []

    def troubled(self: Any, *args: Any, **kwargs: Any) -> Any:
        writes.append("put")
        failing = len(writes) == number
        if failing and when == "before":
            raise trouble
        saved = put(self, *args, **kwargs)
        if failing:
            raise trouble
        return saved

    monkeypatch.setattr(SqliteSaver, "put", troubled)
    return lambda: monkeypatch.setattr(SqliteSaver, "put", put)


@pytest.mark.parametrize(
    ("number", "when"),
    [(1, "after"), (2, "after"), (1, "before"), (2, "before"), (3, "before")],
)
@pytest.mark.parametrize(
    ("trouble", "code", "status"),
    [(KeyboardInterrupt(), 130, RunStatus.STOPPED), (OSError("disk full"), 1, RunStatus.FAILED)],
)
def test_a_trouble_between_the_checkpoint_writes_ends_the_run_and_no_later_node_runs(
    store: LocalRunStore,
    model: ScriptedChatModel,
    script: Script,
    old_run: str,
    monkeypatch: pytest.MonkeyPatch,
    number: int,
    when: str,
    trouble: BaseException,
    code: int,
    status: RunStatus,
) -> None:
    script.replies = [text(NOTED)]
    script.results = [given(USERS)]
    restore = trouble_in_the_checkpoint_write(monkeypatch, number, trouble, when=when)

    result = tell(model, old_run, "auth", "--message", INFORMATION)
    restore()

    assert result.exit_code == code, result.stderr
    new = new_run_id(result)
    assert store.get_run(new).status is status
    assert store.get_run(new).stop_reason
    assert "REPORT" not in model.calls
    calls = len(model.calls)

    refused = resume(model, new)

    assert refused.exit_code == 1
    assert f"again from run {old_run}" in refused.stderr
    assert len(model.calls) == calls
    assert store.get_run(new).status is status
    report = store.read_node_result(new, "report")
    assert report is None or report == store.read_node_result(old_run, "report")


@pytest.mark.parametrize("trouble", [KeyboardInterrupt(), OSError("disk full")])
def test_a_trouble_right_after_the_new_result_is_checkpointed_leaves_a_run_that_resumes_later(
    store: LocalRunStore,
    model: ScriptedChatModel,
    script: Script,
    old_run: str,
    monkeypatch: pytest.MonkeyPatch,
    trouble: BaseException,
) -> None:
    script.replies = [text(NOTED)]
    script.results = [given(USERS)]
    restore = trouble_in_the_checkpoint_write(monkeypatch, 3, trouble, when="after")

    result = tell(model, old_run, "auth", "--message", INFORMATION)
    restore()

    new = new_run_id(result)
    assert store.get_run(new).status in (RunStatus.STOPPED, RunStatus.FAILED)
    assert model.calls == ["AUTH", "AUTH"]
    assert store.read_node_result(new, "auth") == {"schema": "endpoint-auth/1", **given(USERS)}
    model.calls.clear()

    resumed = resume(model, new)

    assert resumed.exit_code == 0, resumed.stderr
    assert model.calls == ["REPORT", "REPORT"]
    assert store.get_run(new).status is RunStatus.SUCCEEDED


@pytest.mark.parametrize("trouble", [KeyboardInterrupt(), OSError("disk full")])
def test_a_trouble_while_the_new_result_is_written_ends_the_run_and_it_cannot_be_resumed(
    store: LocalRunStore,
    model: ScriptedChatModel,
    script: Script,
    old_run: str,
    monkeypatch: pytest.MonkeyPatch,
    trouble: BaseException,
) -> None:
    script.replies = [text(NOTED)]
    script.results = [given(USERS)]
    write = LocalRunStore.write_node_result

    def troubled(self: LocalRunStore, run_id: str, node_id: str, result: Any) -> None:
        if node_id == "auth" and run_id != old_run:
            raise trouble
        write(self, run_id, node_id, result)

    monkeypatch.setattr(LocalRunStore, "write_node_result", troubled)

    result = tell(model, old_run, "auth", "--message", INFORMATION)
    monkeypatch.setattr(LocalRunStore, "write_node_result", write)

    new = new_run_id(result)
    assert store.get_run(new).status in (RunStatus.STOPPED, RunStatus.FAILED)
    assert "REPORT" not in model.calls
    refused = resume(model, new)
    assert refused.exit_code == 1
    assert f"again from run {old_run}" in refused.stderr
    assert "REPORT" not in model.calls


def test_a_trouble_while_the_conversation_is_copied_ends_the_run_and_it_cannot_be_resumed(
    store: LocalRunStore,
    model: ScriptedChatModel,
    script: Script,
    old_run: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script.replies = [text(NOTED)]
    script.results = [given(USERS)]
    append = LocalRunStore.append_message

    def interrupted(self: LocalRunStore, run_id: str, node_id: str, line: dict[str, Any]) -> None:
        if run_id != old_run and node_id == "auth":
            raise KeyboardInterrupt
        append(self, run_id, node_id, line)

    monkeypatch.setattr(LocalRunStore, "append_message", interrupted)

    result = tell(model, old_run, "auth", "--message", INFORMATION)
    monkeypatch.setattr(LocalRunStore, "append_message", append)

    assert result.exit_code == 130
    new = new_run_id(result)
    assert store.get_run(new).status is RunStatus.STOPPED
    assert model.calls == []
    refused = resume(model, new)
    assert refused.exit_code == 1
    assert f"again from run {old_run}" in refused.stderr
    assert model.calls == []


def test_a_later_node_that_fails_leaves_the_new_result_and_resume_starts_at_that_node(
    store: LocalRunStore, model: ScriptedChatModel, script: Script, old_run: str
) -> None:
    script.replies = [text(NOTED)]
    script.results = [given(USERS)]
    model.failing = {"REPORT"}

    result = tell(model, old_run, "auth", "--message", INFORMATION)

    assert result.exit_code == 1
    assert result.stdout == NOTED + "\n"
    new = new_run_id(result)
    assert store.get_run(new).status is RunStatus.FAILED
    assert store.read_node_result(new, "auth") == {"schema": "endpoint-auth/1", **given(USERS)}
    assert row(store, new, "auth").status is NodeStatus.SUCCEEDED
    assert row(store, new, "report").status is NodeStatus.FAILED
    model.failing = set()
    model.calls.clear()
    messages = store.read_messages(new, "auth")

    resumed = resume(model, new)

    assert resumed.exit_code == 0, resumed.stderr
    assert model.calls == ["REPORT", "REPORT"]
    assert store.get_run(new).status is RunStatus.SUCCEEDED
    assert store.read_node_result(new, "report") == {
        "schema": "summary/1",
        "text": "1 endpoint reviewed",
    }
    assert store.read_messages(new, "auth") == messages
    assert store.read_node_result(new, "auth") == {"schema": "endpoint-auth/1", **given(USERS)}
    mark = chat_mark(store.get_run(new))
    assert mark is not None
    assert mark.kind is ChatKind.UPDATE


def test_the_budget_covers_every_model_call_of_the_command_and_resume_starts_at_the_later_node(
    store: LocalRunStore, model: ScriptedChatModel, script: Script, old_run: str
) -> None:
    price = sample_price("scripted")
    chat_node = price.cost(TokenUsage(100, 0, 5)) + price.cost(TokenUsage(7, 0, 3))
    script.replies = [text(NOTED)]
    script.results = [given(USERS)]

    result = tell(
        model,
        old_run,
        "auth",
        "--message",
        INFORMATION,
        "--budget",
        str(chat_node + price.cost(TokenUsage(100, 0, 5)) / 2),
    )

    assert result.exit_code == 130, result.stderr
    new = new_run_id(result)
    assert store.get_run(new).status is RunStatus.STOPPED
    assert (store.get_run(new).stop_reason or "").startswith("budget of")
    assert model.calls == ["AUTH", "AUTH", "REPORT"]
    assert store.read_node_result(new, "auth") == {"schema": "endpoint-auth/1", **given(USERS)}
    model.calls.clear()

    resumed = resume(model, new)

    assert resumed.exit_code == 0, resumed.stderr
    assert model.calls == ["REPORT", "REPORT"]
    assert store.get_run(new).status is RunStatus.SUCCEEDED


def test_a_chat_node_with_no_later_node_gives_its_new_result_and_the_run_succeeds(
    store: LocalRunStore, model: ScriptedChatModel, script: Script, old_run: str
) -> None:
    model.calls.clear()

    result = tell(model, old_run, "report", "--message", INFORMATION)

    assert result.exit_code == 0, result.stderr
    new = new_run_id(result)
    assert store.get_run(new).status is RunStatus.SUCCEEDED
    assert model.calls == ["REPORT", "REPORT"]
    assert store.read_node_result(new, "report") is not None
    assert store.read_node_result(new, "auth") == store.read_node_result(old_run, "auth")


def test_an_update_of_the_first_node_runs_every_later_node_again(
    store: LocalRunStore, model: ScriptedChatModel, script: Script, old_run: str
) -> None:
    result = tell(model, old_run, "list", "--message", INFORMATION)

    assert result.exit_code == 0, result.stderr
    new = new_run_id(result)
    assert store.get_run(new).status is RunStatus.SUCCEEDED
    assert model.calls == ["LIST", "LIST", "AUTH", "AUTH", "AUTH", "REPORT", "REPORT"]
    assert [row(store, new, n).run_id for n in ("list", "auth", "report")] == [new] * 3


def test_a_question_can_follow_an_update_and_so_can_another_update(
    store: LocalRunStore, model: ScriptedChatModel, script: Script, old_run: str
) -> None:
    script.replies = [text(NOTED)]
    script.results = [given(USERS)]
    updated = new_run_id(tell(model, old_run, "auth", "--message", INFORMATION))
    script.replies = [text("Only that guard.")]

    asked = runner.invoke(
        app,
        ["node", "chat", updated, "auth", "--message", "Is that the only guard?"],
        obj={"model_provider": provider_for(model)},
    )

    assert asked.exit_code == 0, asked.stderr
    assert asked.stdout == "Only that guard.\n"
    again_run = [r for r in store.list_runs() if r.note == f"chat with auth of {updated}"]
    assert len(again_run) == 1
    script.replies = [text("Noted again.")]
    script.results = [given(USERS, BOOKS_PUBLIC)]

    second = tell(model, updated, "auth", "--message", "Add /books/v1 as public.")

    assert second.exit_code == 0, second.stderr
    newest = store.get_run(new_run_id(second))
    assert newest.note == f"update by chat with auth of {updated}"
    saved = store.read_node_result(newest.id, "auth")
    assert saved is not None
    assert [e["access"] for e in saved["endpoints"]] == ["authenticated", "public"]


@pytest.mark.parametrize(
    ("args", "complaint"),
    [
        (["nope", "--message", INFORMATION], "no node 'nope'"),
        (["auth", "--message", "  "], "message"),
    ],
)
def test_an_update_is_refused_where_a_question_is_and_makes_no_run(
    store: LocalRunStore,
    model: ScriptedChatModel,
    script: Script,
    old_run: str,
    args: list[str],
    complaint: str,
) -> None:
    result = tell(model, old_run, *args)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert complaint in result.stderr
    assert [run.id for run in store.list_runs()] == [old_run]
    assert model.calls == []


def test_the_reason_of_a_failed_update_is_shown_with_control_characters_written_out(
    store: LocalRunStore, model: ScriptedChatModel, script: Script, old_run: str
) -> None:
    script.replies = [text(NOTED)]
    script.results = [RuntimeError(f"provider said {ESCAPE}")]

    result = tell(model, old_run, "auth", "--message", INFORMATION)

    assert result.exit_code == 1
    assert "\x1b" not in result.stderr
    assert "\\x1bc\\x07" in result.stderr


def broken_run(
    store: LocalRunStore, model: ScriptedChatModel, script: Script, tmp_path: Path, how: str
) -> str:
    script.results = [given(USERS, BOOKS)]
    if how == "failed":
        model.failing = {"REPORT"}
    else:
        model.limited = {"REPORT"}
    flow = write_flow(tmp_path / "flow")
    started = runner.invoke(
        app,
        ["run", "start", "demo", "--flow", str(flow)],
        obj={"model_provider": provider_for(model)},
    )
    assert started.exit_code != 0
    [run] = store.list_runs()
    assert run.status in (RunStatus.FAILED, RunStatus.STOPPED)
    assert row(store, run.id, "report").status is NodeStatus.FAILED
    model.failing, model.limited = set(), set()
    model.calls.clear()
    script.structured.clear()
    return run.id


@pytest.mark.parametrize("how", ["failed", "limited"])
def test_an_update_of_an_earlier_node_works_when_a_later_node_of_the_source_did_not_succeed(
    store: LocalRunStore,
    model: ScriptedChatModel,
    script: Script,
    tmp_path: Path,
    how: str,
) -> None:
    source = broken_run(store, model, script, tmp_path, how)
    script.replies = [text(NOTED)]
    script.results = [given(USERS)]

    result = tell(model, source, "auth", "--message", INFORMATION)

    assert result.exit_code == 0, result.stderr
    new = new_run_id(result)
    assert store.get_run(new).status is RunStatus.SUCCEEDED
    assert model.calls == ["AUTH", "AUTH", "REPORT", "REPORT"]
    assert row(store, new, "report").status is NodeStatus.SUCCEEDED

    asked = runner.invoke(
        app,
        ["node", "chat", source, "auth", "--message", "Is that all?"],
        obj={"model_provider": provider_for(model)},
    )

    assert asked.exit_code == 1
    assert "Only a run that succeeded" in asked.stderr


def test_a_resume_of_an_update_does_not_run_a_later_node_that_finished_before_a_checkpoint_failed(
    store: LocalRunStore,
    model: ScriptedChatModel,
    script: Script,
    old_run: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script.results = [given(USERS)]
    restore = trouble_in_the_checkpoint_write(monkeypatch, 3, OSError("disk full"), when="before")

    result = tell(model, old_run, "list", "--message", INFORMATION)
    restore()

    assert result.exit_code == 1
    new = new_run_id(result)
    assert store.get_run(new).status is RunStatus.FAILED
    assert model.calls == ["LIST", "LIST", "AUTH", "AUTH", "AUTH"]
    model.calls.clear()

    resumed = resume(model, new)

    assert resumed.exit_code == 0, resumed.stderr
    assert model.calls == ["REPORT", "REPORT"]
    assert store.get_run(new).status is RunStatus.SUCCEEDED


TOOL_DEFINITION = f"name: scanner\nimage: scanner:1@sha256:{'a' * 64}\nrun: [scanner]\n"


def test_an_update_whose_later_tool_node_cannot_be_set_up_is_an_error_and_makes_no_run(
    store: LocalRunStore,
    model: ScriptedChatModel,
    script: Script,
    tmp_path: Path,
    muninn_home: Path,
    fake_docker: Any,
) -> None:
    (muninn_home / "tools").mkdir(parents=True)
    (muninn_home / "tools" / "scanner.yaml").write_text(TOOL_DEFINITION, encoding="utf-8")
    flow = write_flow(tmp_path / "flow")
    flow.write_text(
        flow.read_text(encoding="utf-8").replace(
            "  - id: report\n",
            "  - id: scanner\n    kind: tool\n    tool: scanner\n  - id: report\n",
        ),
        encoding="utf-8",
    )
    script.results = [given(USERS, BOOKS)]
    started = runner.invoke(
        app,
        ["run", "start", "demo", "--flow", str(flow)],
        obj={"model_provider": provider_for(model)},
    )
    assert started.exit_code == 0, started.output
    [source] = store.list_runs()
    model.calls.clear()
    fake_docker.touch("server_down")
    script.replies = [text(NOTED)]

    result = tell(model, source.id, "auth", "--message", INFORMATION)

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "Docker cannot be reached" in result.stderr
    assert model.calls == []
    assert store.list_runs() == [source]


@pytest.mark.parametrize("trouble", [KeyboardInterrupt(), OSError("disk full")])
def test_a_resume_of_an_update_whose_flow_was_never_saved_is_refused_without_a_traceback(
    store: LocalRunStore,
    model: ScriptedChatModel,
    script: Script,
    old_run: str,
    monkeypatch: pytest.MonkeyPatch,
    trouble: BaseException,
) -> None:
    write = LocalRunStore.write_flow

    def troubled(self: LocalRunStore, run_id: str, text: str) -> None:
        if run_id != old_run:
            raise trouble
        write(self, run_id, text)

    monkeypatch.setattr(LocalRunStore, "write_flow", troubled)

    result = tell(model, old_run, "auth", "--message", INFORMATION)
    monkeypatch.setattr(LocalRunStore, "write_flow", write)

    new = new_run_id(result)
    assert store.get_run(new).status in (RunStatus.STOPPED, RunStatus.FAILED)

    refused = resume(model, new)

    assert refused.exit_code == 1
    assert isinstance(refused.exception, SystemExit)
    assert f"again from run {old_run}" in refused.stderr
    assert model.calls == []


@pytest.mark.parametrize(
    ("trouble", "code", "status"),
    [(KeyboardInterrupt(), 130, RunStatus.STOPPED), (OSError("disk full"), 1, RunStatus.FAILED)],
)
def test_the_answer_is_printed_when_the_checkpoint_write_after_the_new_result_fails(
    store: LocalRunStore,
    model: ScriptedChatModel,
    script: Script,
    old_run: str,
    monkeypatch: pytest.MonkeyPatch,
    trouble: BaseException,
    code: int,
    status: RunStatus,
) -> None:
    script.replies = [text(NOTED)]
    script.results = [given(USERS)]
    restore = trouble_in_the_checkpoint_write(monkeypatch, 3, trouble, when="before")

    result = tell(model, old_run, "auth", "--message", INFORMATION)
    restore()

    assert result.exit_code == code, result.stderr
    assert result.stdout == NOTED + "\n"
    new = new_run_id(result)
    assert store.get_run(new).status is status
    assert f"Run {new}: {status}." in result.stderr
