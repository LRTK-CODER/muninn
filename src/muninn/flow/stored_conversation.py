import json
from collections.abc import Collection, Sequence
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from muninn.core.models import JsonObject

SAME_AS_STORED = "muninn saved your last structured answer, as it is, as the result of this node."
DIFFERS_FROM_LAST = (
    "muninn saved a result that differs from your last structured answer. muninn keeps the answer "
    "with the fewest check issues, puts back entries that a later answer left out, and merges the "
    "answer to a second look. The saved result of this node is:"
)
SEE_FIRST_OUTPUT = "muninn answers every open tool call at once. Its note is in the first output."


class UnknownRoleError(ValueError):
    pass


def rebuild_conversation(lines: Sequence[JsonObject]) -> list[BaseMessage]:
    """The messages a model was sent, from the lines `Transcript` stored for one node.

    Message IDs and reasoning items are not stored, so they are missing from the result.
    """
    messages: list[BaseMessage] = []
    called: dict[str, str] = {}
    for line in lines:
        role, content = line["role"], line["content"]
        if role == "system":
            messages.append(SystemMessage(content))
        elif role == "assistant":
            calls = [{**call, "type": "tool_call"} for call in line.get("tool_calls", [])]
            called.update({call["id"]: call["name"] for call in calls})
            messages.append(AIMessage(content=content, tool_calls=calls))
        elif role in ("tool", "muninn", "user"):
            call_id = line.get("tool_call_id")
            # An invalid tool call is answered with an output but never stored, and a provider
            # rejects an output that has no call.
            if call_id in called:
                name = called[call_id] if role == "tool" else None
                messages.append(ToolMessage(content=content, tool_call_id=call_id, name=name))
            else:
                messages.append(HumanMessage(content))
        else:
            raise UnknownRoleError(f"cannot rebuild a conversation line with the role {role!r}")
    return messages


def saved_result_notice(
    messages: Sequence[BaseMessage], saved: JsonObject, tool_names: Collection[str]
) -> list[BaseMessage]:
    """The messages muninn adds after a rebuilt conversation to say which result it saved.

    One output for each tool call that has none, so that a provider accepts the history, or one
    message from muninn when no call is open. `tool_names` are the tools of the node: a tool call to
    any other name carries the node's structured answer.
    """
    result = {key: value for key, value in saved.items() if key != "schema"}
    if _last_answer(messages, tool_names) == result:
        text = SAME_AS_STORED
    else:
        text = f"{DIFFERS_FROM_LAST}\n{json.dumps(result)}"
    open_ids = _open_call_ids(messages)
    if not open_ids:
        return [HumanMessage(text)]
    return [
        ToolMessage(content=text if index == 0 else SEE_FIRST_OUTPUT, tool_call_id=call_id)
        for index, call_id in enumerate(open_ids)
    ]


def _open_call_ids(messages: Sequence[BaseMessage]) -> list[str]:
    pending: list[str] = []
    for message in messages:
        if isinstance(message, AIMessage):
            pending += [str(call["id"]) for call in message.tool_calls]
        elif isinstance(message, ToolMessage) and message.tool_call_id in pending:
            pending.remove(message.tool_call_id)
    return pending


def _last_answer(messages: Sequence[BaseMessage], tool_names: Collection[str]) -> JsonObject | None:
    """The last structured answer: the arguments of the last call to a tool that is not one of
    the node's, or the last assistant text that is a JSON object."""
    for message in reversed(messages):
        if not isinstance(message, AIMessage):
            continue
        answers = [call["args"] for call in message.tool_calls if call["name"] not in tool_names]
        if answers:
            return answers[-1]
        if not message.tool_calls:
            parsed = _json_object(message.text)
            if parsed is not None:
                return parsed
    return None


def _json_object(text: str) -> JsonObject | None:
    try:
        parsed: Any = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None
