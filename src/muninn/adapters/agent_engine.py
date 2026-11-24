import contextvars
from collections.abc import Callable
from typing import Any, override
from uuid import UUID, uuid4

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, SummarizationMiddleware, ToolCallRequest
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import LLMResult
from langchain_core.runnables import Runnable, RunnableConfig
from langgraph.types import Command

from muninn.flow.ports import AgentConversation, AgentSpec, CallSource, ModelCalls

SUMMARY_TRIGGER_TOKENS = 100_000
SUMMARY_KEPT_MESSAGES = 20
RECURSION_LIMIT = 1_000_000


class LangChainAgentEngine:
    """Runs each conversation as its own LangChain `create_agent` graph.

    Every conversation keeps the messages its graph last returned and sends them, followed by the
    next user message, with the next `send`. The summarizer shortens them once they pass
    `summary_trigger_tokens`, keeping the last `summary_kept_messages` messages. Only the latest
    messages are kept, so a `send` that raises leaves the conversation as it was before it.
    """

    def __init__(
        self,
        summary_trigger_tokens: int = SUMMARY_TRIGGER_TOKENS,
        summary_kept_messages: int = SUMMARY_KEPT_MESSAGES,
    ) -> None:
        self._trigger_tokens = summary_trigger_tokens
        self._kept_messages = summary_kept_messages

    def open(self, spec: AgentSpec, calls: ModelCalls) -> AgentConversation:
        model = spec.model.model
        summarizer = SummarizationMiddleware(
            model,
            trigger=("tokens", self._trigger_tokens),
            keep=("messages", self._kept_messages),
        )
        graph = create_agent(
            model,
            list(spec.tools),
            system_prompt=spec.instructions,
            middleware=[summarizer, _ToolReplies(spec.name, calls)],
        )
        return _Conversation(graph, _ModelCallBridge(spec.name, calls))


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
            if (metadata or {}).get("lc_source") == "summarization"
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
