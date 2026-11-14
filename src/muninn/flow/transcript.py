from datetime import UTC, datetime

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from muninn.core.models import JsonObject
from muninn.core.ports import RunStore
from muninn.core.pricing import Price, TokenUsage
from muninn.flow.ports import NodeProgress, RunObserver, ignore_events


class Transcript:
    """The messages of one node, appended to the run record as they happen.

    `cost_usd` is None once any model call could not be priced.
    """

    def __init__(
        self,
        store: RunStore,
        run_id: str,
        node_id: str,
        observer: RunObserver = ignore_events,
        price: Price | None = None,
    ) -> None:
        self._store = store
        self._observer = observer
        self._run_id = run_id
        self._node_id = node_id
        self._price = price
        self.messages: list[BaseMessage] = []
        self.input_tokens = 0
        self.output_tokens = 0
        self.tool_calls = 0
        self.cost_usd: float | None = 0.0

    def add(self, role: str, message: BaseMessage) -> BaseMessage:
        self.messages.append(message)
        line: JsonObject = {"role": role, "content": message.text}
        if isinstance(message, AIMessage):
            if message.tool_calls:
                line["tool_calls"] = [
                    {"id": call["id"], "name": call["name"], "args": call["args"]}
                    for call in message.tool_calls
                ]
            line_usage = self._count(message)
            if line_usage:
                line["usage"] = line_usage
        if isinstance(message, ToolMessage):
            line["tool_call_id"] = message.tool_call_id
            self.tool_calls += 1
        line["at"] = datetime.now(UTC).isoformat()
        self._store.append_message(self._run_id, self._node_id, line)
        if isinstance(message, AIMessage | ToolMessage):
            self._observer(
                NodeProgress(
                    node_id=self._node_id,
                    tool=message.name if isinstance(message, ToolMessage) else None,
                    input_tokens=self.input_tokens,
                    output_tokens=self.output_tokens,
                    tool_calls=self.tool_calls,
                )
            )
        return message

    def _count(self, message: AIMessage) -> JsonObject:
        metadata = message.usage_metadata
        if metadata is None:
            self.cost_usd = None
            return {}
        usage = TokenUsage(
            input_tokens=metadata["input_tokens"],
            cached_input_tokens=(metadata.get("input_token_details") or {}).get("cache_read", 0),
            output_tokens=metadata["output_tokens"],
        )
        self.input_tokens += usage.input_tokens
        self.output_tokens += usage.output_tokens
        recorded: JsonObject = {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
        }
        if usage.cached_input_tokens:
            recorded["cached_input_tokens"] = usage.cached_input_tokens
        if self._price is None:
            self.cost_usd = None
        else:
            cost = self._price.cost(usage)
            recorded["cost_usd"] = cost
            if self.cost_usd is not None:
                self.cost_usd += cost
        return recorded
