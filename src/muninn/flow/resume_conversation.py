from collections.abc import Collection, Sequence

from langchain_core.messages import BaseMessage

from muninn.core.models import JsonObject


class UnknownRoleError(ValueError):
    pass


def rebuild_conversation(lines: Sequence[JsonObject]) -> list[BaseMessage]:
    raise NotImplementedError


def saved_result_notice(
    messages: Sequence[BaseMessage], saved: JsonObject, tool_names: Collection[str]
) -> list[BaseMessage]:
    raise NotImplementedError
