import contextvars
import time
from collections.abc import Callable, Sequence
from typing import Any, override
from uuid import UUID, uuid4

from langchain.agents import AgentState, create_agent
from langchain.agents.middleware import (
    AgentMiddleware,
    ModelRequest,
    ModelResponse,
    SummarizationMiddleware,
    ToolCallRequest,
)
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.exceptions import ContextOverflowError
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    RemoveMessage,
    ToolMessage,
)
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.outputs import LLMResult
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langgraph.runtime import Runtime
from langgraph.types import Command

from muninn.adapters.model_retry import RETRY_WAITS, ModelRetry
from muninn.core.errors import ModelCallError
from muninn.flow.ports import AgentConversation, AgentSpec, CallSource, ModelCalls

SUMMARY_TRIGGER_TOKENS = 100_000
SUMMARY_KEPT_MESSAGES = 20
RECURSION_LIMIT = 1_000_000
SUMMARY_SOURCE = "summarization"
CONTEXT_LIMIT_CODE = "context_length_exceeded"
THINKING_BLOCKS = frozenset({"thinking", "redacted_thinking"})
TOO_LONG_TO_SUMMARIZE = (
    "Here is a summary of the conversation to date:\n\n"
    "The earlier conversation was too long to summarize and is not shown."
)


class LangChainAgentEngine:
    """Runs each conversation as its own LangChain `create_agent` graph.

    Every conversation keeps the messages its graph last returned and sends them, followed by the
    next user message, with the next `send`. The summarizer shortens them once they pass the
    trigger their model names, or else `summary_trigger_tokens`, keeping the last
    `summary_kept_messages` messages. Only the latest messages are kept, so a `send` that raises
    leaves the conversation as it was before it.

    A model call that fails in a way that may pass, the summarizer's included, is tried again after
    each of `retry_waits` seconds: see `wait_at_least`. `sleep` does the waiting.
    """

    def __init__(
        self,
        summary_trigger_tokens: int = SUMMARY_TRIGGER_TOKENS,
        summary_kept_messages: int = SUMMARY_KEPT_MESSAGES,
        retry_waits: Sequence[float] = RETRY_WAITS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._trigger_tokens = summary_trigger_tokens
        self._kept_messages = summary_kept_messages
        self._retry_waits = tuple(retry_waits)
        self._sleep = sleep

    def open(self, spec: AgentSpec, calls: ModelCalls) -> AgentConversation:
        model = spec.model.model
        named = spec.model.summary_trigger_tokens
        trigger = self._trigger_tokens if named is None else named
        retry = ModelRetry(calls, spec.name, self._retry_waits, self._sleep)
        summarizer = _KeepsHumanMessages(
            model,
            retry,
            trigger=("tokens", trigger),
            keep=("messages", self._kept_messages),
            trim_tokens_to_summarize=None,
        )
        graph = create_agent(
            model,
            list(spec.tools),
            system_prompt=spec.instructions,
            middleware=[summarizer, _RetriesModelCalls(retry), _ToolReplies(spec.name, calls)],
        )
        return _Conversation(graph, _ModelCallBridge(spec.name, calls))


def _is_summary(message: BaseMessage) -> bool:
    return message.additional_kwargs.get("lc_source") == SUMMARY_SOURCE


def _without_thinking(message: BaseMessage) -> BaseMessage:
    """The message without its `thinking` and `redacted_thinking` blocks, or the same message when
    it has none. Anthropic binds a thinking block to the messages before it, so once a summary
    changed those, a request that sends the block back is refused."""
    if isinstance(message.content, str):
        return message
    blocks = [
        block
        for block in message.content
        if not (isinstance(block, dict) and block.get("type") in THINKING_BLOCKS)
    ]
    if len(blocks) == len(message.content):
        return message
    return message.model_copy(update={"content": blocks})


def _refused_as_too_long(error: ModelCallError) -> bool:
    """Whether the provider refused the call for the context limit. The adapters keep the provider's
    error as the cause: LangChain's overflow error, or with status 400 an error that carries only
    the provider's code."""
    cause = error.__cause__
    return (
        isinstance(cause, ContextOverflowError)
        or getattr(cause, "code", None) == CONTEXT_LIMIT_CODE
    )


class _KeepsHumanMessages(SummarizationMiddleware):
    """Summarizes like LangChain's middleware, then puts back the first and the latest human
    message, word for word, so a summary never replaces muninn's task or its latest instruction.

    The summarizer still reads both. After a summary the messages are: the first, the summary, the
    latest when it is not the first and not among the kept messages, then the kept messages.

    No summary is made when it could replace only those two messages, and a summary that is not
    shorter than the messages it replaces is not used. When the model refuses the summary prompt as
    too long, the messages it would have replaced are dropped and a line that says so stands where
    the summary would.

    Whenever the history is replaced, the messages that go on lose their `thinking` and
    `redacted_thinking` blocks: see `_without_thinking`.

    The summarizer's model call is tried again by `retry` and not by LangChain, whose own retries
    send a call again whatever failed.
    """

    def __init__(self, model: BaseChatModel, retry: ModelRetry, **options: Any) -> None:
        super().__init__(model, **options)
        self._summary_model = RunnableLambda(
            lambda prompt, config: retry.run(
                CallSource.SUMMARIZATION, lambda: self.model.invoke(prompt, config=config)
            )
        )

    @override
    def before_model(self, state: AgentState[Any], runtime: Runtime[Any]) -> dict[str, Any] | None:
        update = self._replace_history(state, runtime)
        if update is None:
            return None
        return {
            **update,
            "messages": [_without_thinking(message) for message in update["messages"]],
        }

    def _replace_history(
        self, state: AgentState[Any], runtime: Runtime[Any]
    ) -> dict[str, Any] | None:
        messages = state["messages"]
        said = [
            message
            for message in messages
            if isinstance(message, HumanMessage) and not _is_summary(message)
        ]
        if not said:
            return super().before_model(state, runtime)
        first, latest = said[0], said[-1]
        # LangChain has no public way to ask which messages a summary would replace.
        cutoff = self._determine_cutoff_index(messages)
        if all(message is first or message is latest for message in messages[:cutoff]):
            return None
        try:
            update = super().before_model(state, runtime)
        except ModelCallError as error:
            if not _refused_as_too_long(error):
                raise
            too_long = HumanMessage(
                TOO_LONG_TO_SUMMARIZE, additional_kwargs={"lc_source": SUMMARY_SOURCE}
            )
            removal = RemoveMessage(id=REMOVE_ALL_MESSAGES)
            update = {"messages": [removal, too_long, *messages[cutoff:]]}
        if update is None:
            return None
        removal, summary, *kept = update["messages"]
        replaced = [
            message
            for message in messages[:cutoff]
            if message is not first and message is not latest
        ]
        if count_tokens_approximately([summary]) >= count_tokens_approximately(replaced):
            return None
        kept_ids = {message.id for message in kept}
        before_summary = [first] if first.id not in kept_ids else []
        after_summary = [latest] if latest is not first and latest.id not in kept_ids else []
        return {"messages": [removal, *before_summary, summary, *after_summary, *kept]}


class _RetriesModelCalls(AgentMiddleware):
    """Tries the model call of the agent again when `retry` says so. Each try is a model call of
    its own, so every one reaches `ModelCalls.starting`."""

    def __init__(self, retry: ModelRetry) -> None:
        super().__init__()
        self._retry = retry

    @override
    def wrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], ModelResponse[Any]],
    ) -> ModelResponse[Any] | AIMessage:
        return self._retry.run(CallSource.AGENT, lambda: handler(request))


class _ToolReplies(AgentMiddleware):
    """Reports each tool reply to `ModelCalls` when its tool call ends, not when the next model
    call sends it. The reply gets an id if it has none, and goes on to the agent as it is."""

    def __init__(self, conversation: str, calls: ModelCalls) -> None:
        super().__init__()
        self._conversation = conversation
        self._calls = calls

    @override
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        result = handler(request)
        if isinstance(result, ToolMessage):
            if result.id is None:
                result.id = str(uuid4())
            self._calls.replied(self._conversation, result)
        return result


class _Conversation:
    def __init__(self, graph: Runnable[Any, Any], bridge: "_ModelCallBridge") -> None:
        self._graph = graph
        self._bridge = bridge
        self._messages: list[BaseMessage] = []

    def send(self, message: str) -> str:
        config: RunnableConfig = {
            "callbacks": [self._bridge],
            "recursion_limit": RECURSION_LIMIT,
        }
        # LangGraph merges the callbacks and configuration of a run it finds in the current
        # context, such as the tool call of a main agent that opened this sub-agent. An empty
        # context makes every conversation a run of its own that reports only to its own bridge.
        state = contextvars.Context().run(
            self._graph.invoke, {"messages": [*self._messages, HumanMessage(message)]}, config
        )
        self._messages = state["messages"]
        last = self._messages[-1]
        return last.text if isinstance(last, AIMessage) else ""


class _ModelCallBridge(BaseCallbackHandler):
    """Turns LangChain's chat model callbacks into `ModelCalls` for one conversation."""

    raise_error = True

    def __init__(self, conversation: str, calls: ModelCalls) -> None:
        self._conversation = conversation
        self._calls = calls
        self._sources: dict[UUID, CallSource] = {}

    @override
    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        source = (
            CallSource.SUMMARIZATION
            if (metadata or {}).get("lc_source") == SUMMARY_SOURCE
            else CallSource.AGENT
        )
        self._calls.starting(self._conversation, source, messages[0])
        self._sources[run_id] = source

    @override
    def on_llm_end(
        self,
        response: LLMResult,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> Any:
        source = self._sources.pop(run_id, CallSource.AGENT)
        message = getattr(response.generations[0][0], "message", None)
        if not isinstance(message, AIMessage):
            raise TypeError(f"a chat model returned {type(message).__name__}, not an AI message")
        self._calls.finished(self._conversation, source, message)

    @override
    def on_llm_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> Any:
        self._sources.pop(run_id, None)
