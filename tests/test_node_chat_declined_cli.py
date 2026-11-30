from collections.abc import Sequence

from langchain_core.messages import AIMessage, BaseMessage

from fakes import ScriptedChatModel
from muninn.adapters.run_store import LocalRunStore
from muninn.core.models import RunStatus
from muninn.flow.failed_calls import ModelDeclinedError
from test_node_chat_cli import QUESTION, _demo_schemas, chat, model, new_run_id, old_run, store

__all__ = ["_demo_schemas", "model", "old_run", "store"]


def declined(messages: Sequence[BaseMessage]) -> AIMessage:
    reply = AIMessage(
        content="", usage_metadata={"input_tokens": 100, "output_tokens": 4, "total_tokens": 104}
    )
    raise ModelDeclinedError(reply, "cyber", "Declined by a classifier.")


def test_a_declined_node_chat_fails_the_run_and_records_the_declined_reply(
    store: LocalRunStore, model: ScriptedChatModel, old_run: str
) -> None:
    model.respond = declined

    result = chat(model, old_run, "auth", "--message", QUESTION)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "the model declined the request (category cyber): Declined by a classifier." in (
        result.stderr
    )
    new = new_run_id(result)
    assert store.get_run(new).status is RunStatus.FAILED
    last = store.read_messages(new, "auth")[-1]
    assert last["declined"] == {
        "source": "agent",
        "category": "cyber",
        "explanation": "Declined by a classifier.",
    }
