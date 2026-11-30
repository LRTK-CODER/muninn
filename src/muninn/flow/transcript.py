from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from functools import partial
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from muninn.core.models import Billing, JsonObject
from muninn.core.ports import RunStore
from muninn.core.pricing import Price, TokenUsage
from muninn.core.spend import Payer
from muninn.core.usage import Usage
from muninn.flow.allowance import Allowance, PaidAllowance
from muninn.flow.failed_calls import ModelDeclinedError
from muninn.flow.ports import CallSource, NodeProgress, RunObserver, ignore_events, not_measured


class Transcript:
    """The messages of one conversation of a node, appended to the run record as they happen.

    The transcript the runner makes is the node's main conversation, and its totals are the
    node's. `subagent` opens the transcript of a sub-agent's conversation: it keeps its own totals
    at its own price and adds each of them to the node's totals as well.

    `model_retries` counts the retries of this conversation's own model calls, not those of a
    sub-agent. `send_backs` counts the replies muninn sent back to this conversation's agent.
    `cost_usd` is None once any model reply carried no usage data. `usage` returns the
    subscription usage the model reported most recently.
    """

    def __init__(
        self,
        store: RunStore,
        run_id: str,
        node_id: str,
        price: Price,
        observer: RunObserver = ignore_events,
    ) -> None:
        self._store = store
        self._observer = observer
        self._run_id = run_id
        self._node_id = node_id
        self._price = price
        self._write: Callable[[JsonObject], None] = partial(store.append_message, run_id, node_id)
        self._node: Transcript = self
        self.allowance: Allowance | PaidAllowance = Allowance()
        self.usage: Callable[[], Usage | None] = not_measured
        self.messages: list[BaseMessage] = []
        self.input_tokens = 0
        self.output_tokens = 0
        self.cached_input_tokens = 0
        self.tool_calls = 0
        self.model_calls = 0
        self.model_retries = 0
        self.send_backs = 0
        self.cost_usd: float | None = 0.0

    def subagent(
        self,
        number: int,
        price: Price,
        usage: Callable[[], Usage | None],
        provider: str,
        billing: Billing,
    ) -> "Transcript":
        """The transcript of sub-agent `number`, which shares this transcript's allowance and
        charges its calls to the model it runs on.

        `usage` is the usage reader of that model, `provider` and `billing` say who it bills.
        """
        conversation = Transcript(self._store, self._run_id, self._node_id, price, self._observer)
        conversation._write = partial(
            self._store.append_subagent_message, self._run_id, self._node_id, number
        )
        conversation._node = self._node
        conversation.allowance = self.allowance.paid_by(
            Payer(provider, billing, self._run_id, self._node_id)
        )
        conversation.usage = usage
        return conversation

    def add(self, role: str, message: BaseMessage) -> BaseMessage:
        self.messages.append(message)
        return self._record(role, message)

    def declined(self, error: ModelDeclinedError, source: CallSource) -> None:
        """Record the reply the provider declined as an assistant line with a `declined` entry,
        and count its usage. The reply does not join `messages`: the conversation stops."""
        self._record(
            "assistant",
            error.reply,
            {"source": source.value, "category": error.category, "explanation": error.explanation},
        )

    def _record(
        self, role: str, message: BaseMessage, declined: JsonObject | None = None
    ) -> BaseMessage:
        line: JsonObject = {"role": role, "content": message.text}
        if isinstance(message, AIMessage):
            if message.tool_calls:
                line["tool_calls"] = [
                    {"id": call["id"], "name": call["name"], "args": call["args"]}
                    for call in message.tool_calls
                ]
            line_usage = self.count(message)
            if line_usage:
                line["usage"] = line_usage
        if declined is not None:
            line["declined"] = declined
        if isinstance(message, ToolMessage):
            line["tool_call_id"] = message.tool_call_id
            if role == "tool":
                for totals in self._totals():
                    totals.tool_calls += 1
        line["at"] = datetime.now(UTC).isoformat()
        self._write(line)
        if isinstance(message, AIMessage | ToolMessage):
            node = self._node
            self._observer(
                NodeProgress(
                    node_id=self._node_id,
                    tool=message.name if isinstance(message, ToolMessage) else None,
                    input_tokens=node.input_tokens,
                    output_tokens=node.output_tokens,
                    tool_calls=node.tool_calls,
                    usage=self.usage(),
                )
            )
        return message

    def begin_pass(self, number: int, total: int) -> None:
        """Start a new pass of the node: the model sees no messages, the counters keep adding."""
        self.messages = []
        line: JsonObject = {
            "role": "muninn",
            "content": f"pass {number} of {total}",
            "at": datetime.now(UTC).isoformat(),
        }
        self._write(line)

    def retried(self, note: str, *, cost_unknown: bool = False) -> None:
        """Record that a failed model call is being tried again. When the provider may have billed
        it, the cost is unknown, as for a reply with no usage data."""
        self.model_retries += 1
        if cost_unknown:
            self.forget_cost()
        self._write({"role": "retry", "content": note, "at": datetime.now(UTC).isoformat()})

    def sent_back(self) -> None:
        self.send_backs += 1

    def count(self, message: AIMessage) -> JsonObject:
        """Add a reply's usage and cost to the totals and the allowance, and return them.

        `add` does this for the replies it records. Call it alone for a reply that is not recorded.
        """
        for totals in self._totals():
            totals.model_calls += 1
        metadata = message.usage_metadata
        if metadata is None:
            self.forget_cost()
            return {}
        details: Mapping[str, Any] = metadata.get("input_token_details") or {}
        usage = TokenUsage(
            input_tokens=metadata["input_tokens"],
            cached_input_tokens=details.get("cache_read") or 0,
            output_tokens=metadata["output_tokens"],
            cache_write_tokens=sum(
                details.get(key) or 0
                for key in (
                    "cache_creation",
                    "ephemeral_5m_input_tokens",
                    "ephemeral_1h_input_tokens",
                )
            ),
        )
        cost = self._price.cost(usage)
        for totals in self._totals():
            totals.input_tokens += usage.input_tokens
            totals.output_tokens += usage.output_tokens
            totals.cached_input_tokens += usage.cached_input_tokens
            if totals.cost_usd is not None:
                totals.cost_usd += cost
        self.allowance.add(cost)
        recorded: JsonObject = {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
        }
        if usage.cached_input_tokens:
            recorded["cached_input_tokens"] = usage.cached_input_tokens
        if usage.cache_write_tokens:
            recorded["cache_write_tokens"] = usage.cache_write_tokens
        recorded["cost_usd"] = cost
        return recorded

    def forget_cost(self) -> None:
        """Record that what a model call cost is not known, as for a reply with no usage data."""
        for totals in self._totals():
            totals.cost_usd = None
        self.allowance.add(None)

    def _totals(self) -> tuple["Transcript", ...]:
        return (self,) if self._node is self else (self, self._node)
