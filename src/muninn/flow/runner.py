from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Annotated, Any, TypedDict

from langchain_core.messages import BaseMessage, HumanMessage
from langchain_core.runnables import RunnableConfig, RunnableLambda
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from muninn.core.checks import SourceLines, check_result, is_in_source
from muninn.core.errors import (
    BudgetReachedError,
    FlowLoadError,
    ModelUnavailableError,
    RunIdTakenError,
    RunInProgressError,
    RunNotResumableError,
    SkillNotFoundError,
    ToolUnavailableError,
    UsageLimitError,
)
from muninn.core.flow import (
    AgentNode,
    AuditNode,
    Flow,
    ModelSpec,
    Node,
    ToolNode,
    flow_digest,
    flow_text,
    repeat_problem,
    rerun_flow,
)
from muninn.core.models import (
    ChatKind,
    ChatMark,
    JsonObject,
    NodeRun,
    NodeStatus,
    Project,
    Run,
    RunStatus,
    SubagentRun,
    chat_mark,
    chat_note,
    new_run_id,
    update_note,
)
from muninn.core.ports import RunStore, SpendBook
from muninn.core.pricing import Price
from muninn.core.results import (
    RESULT_SCHEMAS,
    Evidence,
    NodeResult,
    ResultInParts,
    holds_kept_result,
)
from muninn.core.skills import skill_digest, skill_path
from muninn.core.spend import Payer
from muninn.core.tool_execution import ToolExecution, tool_output
from muninn.flow.agent import (
    AgentAnswer,
    AgentTask,
    continue_conversation,
    give_result_again,
    run_agent,
)
from muninn.flow.allowance import Allowance
from muninn.flow.audit import AuditTask, SubagentModel, run_audit
from muninn.flow.no_tool_runner import NoToolRunner
from muninn.flow.ports import (
    AgentEngine,
    ChatModel,
    ModelProvider,
    NodeFinished,
    NodeStarted,
    RunObserver,
    SkillScripts,
    ToolRunner,
    UsageLimitReached,
    ignore_events,
)
from muninn.flow.stored_conversation import (
    UnknownRoleError,
    rebuild_conversation,
    saved_result_notice,
)
from muninn.flow.tools import SourceSandbox, build_tools
from muninn.flow.transcript import Transcript


def _merge[T](left: dict[str, T], right: dict[str, T]) -> dict[str, T]:
    return {**left, **right}


class FlowState(TypedDict):
    # Node ids cannot start with "_", so these keys never collide with a graph node name.
    _results: Annotated[dict[str, JsonObject], _merge]
    _issues: Annotated[dict[str, list[JsonObject]], _merge]


class NodeFailedError(Exception):
    def __init__(self, node_id: str, reason: str) -> None:
        super().__init__(f"node {node_id} failed: {reason}")


def _now() -> datetime:
    return datetime.now(UTC)


RUN_ID_ATTEMPTS = 5


@dataclass(frozen=True, slots=True)
class Resolved:
    chat: ChatModel
    price: Price


@dataclass(frozen=True, slots=True)
class AgentStep:
    position: int
    node: AgentNode
    spec: str
    resolved: Resolved | None
    tools: list[BaseTool]
    source_lines: SourceLines


@dataclass(frozen=True, slots=True)
class ToolStep:
    position: int
    node: ToolNode
    source: Path


@dataclass(frozen=True, slots=True)
class AuditStep:
    position: int
    node: AuditNode
    spec: str
    resolved: Resolved | None
    subagent_spec: str
    subagent: Resolved | None
    source: Path


type Step = AgentStep | ToolStep | AuditStep
type ModelStep = AgentStep | AuditStep
type NodeWork = Callable[[FlowState, ChatModel, Transcript], tuple[JsonObject, list[JsonObject]]]


@dataclass(frozen=True, slots=True)
class _Kept:
    row: NodeRun
    result: JsonObject
    issues: list[JsonObject]
    messages: list[JsonObject]
    execution: JsonObject | None = None
    stderr: str | None = None
    output: Path | None = None
    subagents: list[tuple[SubagentRun, list[JsonObject]]] = field(default_factory=list)
    handles: Path | None = None
    bookkeeping: Path | None = None


@dataclass(frozen=True, slots=True)
class ChatAnswer:
    run: Run
    text: str | None


def _no_new_result(run_id: str, mark: ChatMark) -> RunNotResumableError:
    return RunNotResumableError(
        f"run {run_id} is an update to node {mark.node_id!r} of run "
        f"{mark.source_run_id}, and the node has no new result yet, so no later node may "
        f"run. Tell the node again from run {mark.source_run_id}."
    )


@dataclass(frozen=True, slots=True)
class _Exchange:
    status: RunStatus
    reason: str | None
    text: str | None
    result: JsonObject | None = None
    issues: list[JsonObject] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Engine:
    store: RunStore
    provider: ModelProvider
    checkpointer: BaseCheckpointSaver[Any]
    schemas: Mapping[str, type[NodeResult]] = field(default_factory=lambda: RESULT_SCHEMAS)
    observer: RunObserver = ignore_events
    tool_runner: ToolRunner = field(default_factory=NoToolRunner)
    prices: Mapping[str, Price] = field(kw_only=True)
    budget: float | None = field(default=None, kw_only=True)
    spend_book: SpendBook | None = field(default=None, kw_only=True)
    agent_engine: AgentEngine | None = field(default=None, kw_only=True)
    skill_scripts: Callable[[Path], SkillScripts] | None = field(default=None, kw_only=True)

    def start(self, project: Project, flow: Flow, note: str | None = None) -> Run:
        steps = self._steps(project.name, flow, resolve_from=0)
        text = flow_text(flow)
        run = Run(
            id=new_run_id(_now()),
            project=project.name,
            flow_name=flow.name,
            flow_sha256=flow_digest(flow),
            source_snapshot=project.source_snapshot,
            note=note,
            status=RunStatus.RUNNING,
            started_at=_now(),
        )
        with ExitStack() as held:
            run = self._create_run(held, run)
            self.store.write_flow(run.id, text)
            self._mark_pending(run.id, steps)
            return self._execute(run, steps, {"_results": {}, "_issues": {}}, _config(run.id))

    def rerun(self, source_run_id: str, flow: Flow, from_node: str, note: str | None = None) -> Run:
        source = self.store.get_run(source_run_id)
        ids = [node.id for node in flow.nodes]
        if from_node not in ids:
            raise RunNotResumableError(
                f"flow {flow.name!r} has no node {from_node!r}; nodes: {', '.join(ids)}"
            )
        index = ids.index(from_node)
        steps = self._steps(source.project, flow, resolve_from=index)
        with self.store.read_run(source):
            saved = Flow.model_validate_json(self.store.read_flow(source.id))
            earlier = self._reusable(source, saved, flow, index)
        for kept in earlier:
            if holds_kept_result(kept.row.status, kept.result):
                raise RunNotResumableError(
                    f"node {kept.row.node_id!r} of run {source.id} was stopped and kept its "
                    f"result as incomplete, so no later node runs from it. Rerun from "
                    f"{kept.row.node_id!r} or start a new run."
                )
        recorded = rerun_flow(saved, flow, index)
        text = flow_text(recorded)
        run = Run(
            id=new_run_id(_now()),
            project=source.project,
            flow_name=flow.name,
            flow_sha256=flow_digest(recorded),
            source_snapshot=source.source_snapshot,
            note=note or f"rerun of {source.id} from {from_node}",
            status=RunStatus.RUNNING,
            started_at=_now(),
        )
        with ExitStack() as held:
            run = self._create_run(held, run)
            self.store.write_flow(run.id, text)
            for kept in earlier:
                self._copy_node(run.id, kept)
            self._mark_pending(run.id, steps[index:])
            if not earlier:
                return self._execute(run, steps, {"_results": {}, "_issues": {}}, _config(run.id))
            return self._execute(run, steps, None, self._seed_state(run.id, steps, earlier))

    def _create_run(self, held: ExitStack, run: Run) -> Run:
        """Hold a new run and write its row. An id that is taken, or held by another process, or
        whose folder another process removed while it was being held, is drawn again. The run
        stays held until `held` closes."""
        for attempt in range(RUN_ID_ATTEMPTS):
            if attempt:
                run = replace(run, id=new_run_id(_now()))
            with ExitStack() as trial:
                try:
                    trial.enter_context(self.store.hold_run(run))
                    self.store.create_run(run)
                except (RunIdTakenError, RunInProgressError, FileNotFoundError):
                    continue
                held.enter_context(trial.pop_all())
                return run
        raise RunIdTakenError(
            f"no free run id after {RUN_ID_ATTEMPTS} attempts; the last was {run.id}"
        )

    def _seed_state(
        self, run_id: str, steps: Sequence[Step], kept: Sequence[_Kept]
    ) -> RunnableConfig:
        graph = self._graph(run_id, steps, Allowance())
        config = graph.update_state(_config(run_id), {"_results": {}, "_issues": {}}, as_node=START)
        for node in kept:
            config = self._seed_node(graph, config, node.row.node_id, node.result, node.issues)
        return config

    @staticmethod
    def _seed_node(
        graph: CompiledStateGraph[FlowState, None, FlowState, FlowState],
        config: RunnableConfig,
        node_id: str,
        result: JsonObject,
        issues: list[JsonObject],
    ) -> RunnableConfig:
        return graph.update_state(
            config,
            {"_results": {node_id: result}, "_issues": {node_id: issues}},
            as_node=node_id,
        )

    def chat(
        self, source_run_id: str, node_id: str, message: str, *, update: bool = False
    ) -> "ChatAnswer":
        """Ask a finished agent node a question in its own conversation, in a new run.

        A question copies every node of the old run before the model is called, so the new run
        has nothing left to resume whatever the exchange does. With `update` the node then gives
        its result again, and the nodes after it run again with it. The old run is not written."""
        if not message.strip():
            raise RunNotResumableError("the message is empty")
        source = self.store.get_run(source_run_id)
        with self.store.read_run(source):
            text = self.store.read_flow(source.id)
            saved = Flow.model_validate_json(text)
            node = self._chat_node(source, saved, node_id, update=update)
            index = [n.id for n in saved.nodes].index(node_id)
            copied = self._reusable(source, saved, saved, index + 1 if update else len(saved.nodes))
        kept = copied[index]
        if kept.row.status is not NodeStatus.SUCCEEDED:
            raise RunNotResumableError(
                f"node {node_id!r} of run {source.id} did not succeed (status {kept.row.status})"
            )
        try:
            earlier_messages = rebuild_conversation(kept.messages)
        except UnknownRoleError as error:
            raise RunNotResumableError(f"node {node_id!r}: {error}") from error
        steps = self._steps(
            source.project, saved, resolve_from=index if update else len(saved.nodes)
        )
        [step] = [s for s in steps if isinstance(s, AgentStep) and s.node.id == node_id]
        resolved = step.resolved or self._resolve(node, saved.model_for(node))
        run = Run(
            id=new_run_id(_now()),
            project=source.project,
            flow_name=source.flow_name,
            flow_sha256=source.flow_sha256,
            source_snapshot=source.source_snapshot,
            note=(update_note if update else chat_note)(node_id, source.id),
            status=RunStatus.RUNNING,
            started_at=_now(),
        )
        allowance = Allowance(self.budget, book=self.spend_book)
        reply: str | None = None
        with ExitStack() as held:
            run = self._create_run(held, run)
            try:
                self.store.write_flow(run.id, text)
                if not update:
                    for each in copied:
                        self._copy_node(run.id, each)
                    self._seed_state(run.id, steps, copied)
                    done = self._exchange(
                        run, step, len(steps), resolved, kept, earlier_messages, message, allowance
                    )
                    return self._ended(run, done.status, done.reason, done.text)
                before = copied[:index]
                for each in before:
                    self._copy_node(run.id, each)
                self._copy_messages(run.id, kept)
                self._mark_pending(run.id, steps[index + 1 :])
                config = self._seed_state(run.id, steps, before)
                task = AgentTask(
                    step.node,
                    self._schema(step.node),
                    {each.row.node_id: each.result for each in before},
                    {each.row.node_id: each.issues for each in before},
                    step.source_lines,
                )
                done = self._exchange(
                    run,
                    step,
                    len(steps),
                    resolved,
                    kept,
                    earlier_messages,
                    message,
                    allowance,
                    task,
                )
                reply = done.text
                if done.status is not RunStatus.SUCCEEDED or done.result is None:
                    return self._ended(run, done.status, done.reason, reply)
                graph = self._graph(run.id, steps, Allowance())
                config = self._seed_node(graph, config, node_id, done.result, done.issues)
                finished = self._execute(run, steps, None, config, allowance)
                return ChatAnswer(finished, reply)
            except KeyboardInterrupt:
                return self._ended(run, RunStatus.STOPPED, "interrupted", reply)
            except Exception as error:  # noqa: BLE001
                return self._ended(run, RunStatus.FAILED, str(error), reply)

    def _ended(
        self, run: Run, status: RunStatus, reason: str | None, text: str | None = None
    ) -> "ChatAnswer":
        finished = replace(run, status=status, stop_reason=reason, ended_at=_now())
        self.store.save_run(finished)
        return ChatAnswer(finished, text)

    def _chat_node(
        self, source: Run, saved: Flow, node_id: str, *, update: bool = False
    ) -> AgentNode:
        if update and source.status is RunStatus.RUNNING:
            raise RunNotResumableError(
                f"run {source.id} is still running. Wait for it to end before an update."
            )
        if not update and source.status is not RunStatus.SUCCEEDED:
            raise RunNotResumableError(
                f"run {source.id} has status {source.status}. Only a run that succeeded can be "
                "asked, because the new run copies every node."
            )
        ids = [node.id for node in saved.nodes]
        if node_id not in ids:
            raise RunNotResumableError(
                f"run {source.id} has no node {node_id!r}; nodes: {', '.join(ids)}"
            )
        node = saved.nodes[ids.index(node_id)]
        if isinstance(node, ToolNode):
            raise RunNotResumableError(
                f"node {node_id!r} is a tool node. Only an agent node chats."
            )
        if isinstance(node, AuditNode):
            raise RunNotResumableError(
                f"node {node_id!r} is an audit node, which has no single conversation"
            )
        if node.repeat > 1:
            raise RunNotResumableError(
                f"node {node_id!r} ran {node.repeat} passes, so it has no single conversation"
            )
        if issubclass(self._schema(node), ResultInParts):
            raise RunNotResumableError(
                f"node {node_id!r} gives its result in parts, so it has no single conversation"
            )
        return node

    def _exchange(  # noqa: PLR0913
        self,
        run: Run,
        step: AgentStep,
        total: int,
        resolved: Resolved,
        kept: _Kept,
        earlier_messages: list[BaseMessage],
        message: str,
        allowance: Allowance,
        task: AgentTask | None = None,
    ) -> _Exchange:
        node, chat = step.node, resolved.chat
        transcript = Transcript(self.store, run.id, node.id, resolved.price, self.observer)
        transcript.usage = chat.usage
        transcript.allowance = allowance.paid_by(_payer(step.spec, chat, run.id, node.id))
        transcript.messages = earlier_messages
        started = _now()
        issues = kept.issues if task is None else []

        def record(status: NodeStatus, error: str | None = None) -> None:
            ended = None if status is NodeStatus.RUNNING else _now()
            before, spent = kept.row.cost_usd, transcript.cost_usd
            self.store.save_node_run(
                replace(
                    kept.row,
                    run_id=run.id,
                    status=status,
                    started_at=started,
                    ended_at=ended,
                    model=step.spec,
                    billing=chat.billing,
                    input_tokens=kept.row.input_tokens + transcript.input_tokens,
                    output_tokens=kept.row.output_tokens + transcript.output_tokens,
                    cost_usd=None if before is None or spent is None else before + spent,
                    tool_calls=kept.row.tool_calls + transcript.tool_calls,
                    error=error,
                )
            )
            if ended is not None:
                self.observer(
                    NodeFinished(
                        node_id=node.id,
                        status=status,
                        seconds=(ended - started).total_seconds(),
                        input_tokens=transcript.input_tokens,
                        output_tokens=transcript.output_tokens,
                        tool_calls=transcript.tool_calls,
                        error=error,
                        usage=transcript.usage(),
                        issues=len(issues),
                    )
                )

        record(NodeStatus.RUNNING)
        self.observer(NodeStarted(node.id, step.position, total))
        status, reason, answer, result = RunStatus.SUCCEEDED, None, None, None
        try:
            for notice in saved_result_notice(earlier_messages, kept.result, node.tools):
                transcript.add("muninn", notice)
            transcript.add("user", HumanMessage(message))
            answer = continue_conversation(chat.model, step.tools, transcript)
            if task is not None:
                given = give_result_again(task, chat.model, transcript, chat.structured_output)
                issues = [issue.to_json() for issue in given.issues]
                if issues:
                    self.store.write_node_issues(run.id, node.id, issues)
                self.store.write_node_result(run.id, node.id, given.result)
                result = given.result
        except KeyboardInterrupt:
            status, reason = RunStatus.STOPPED, "interrupted"
        except (UsageLimitError, BudgetReachedError) as error:
            status, reason = RunStatus.STOPPED, str(error)
        except Exception as error:  # noqa: BLE001
            status, reason = RunStatus.FAILED, str(error)
        record(NodeStatus.SUCCEEDED if reason is None else NodeStatus.FAILED, reason)
        return _Exchange(status, reason, answer, result, issues if task is not None else [])

    def _copy_messages(self, run_id: str, kept: _Kept) -> None:
        for message in kept.messages:
            self.store.append_message(run_id, kept.row.node_id, message)

    def _reusable(self, source: Run, saved: Flow, flow: Flow, index: int) -> list[_Kept]:
        rows = {row.node_id: row for row in self.store.list_node_runs(source.id)}
        kept: list[_Kept] = []
        for position, node in enumerate(flow.nodes[:index]):
            was = saved.nodes[position].id if position < len(saved.nodes) else None
            if was != node.id:
                raise RunNotResumableError(
                    f"run {source.id} cannot be rerun with this flow: node {position} is "
                    f"{node.id!r} here but {was!r} in the run"
                )
            result = self.store.read_node_result(source.id, node.id)
            if result is None or node.id not in rows:
                raise RunNotResumableError(
                    f"run {source.id} has no saved result for node {node.id!r}"
                )
            try:
                self._schema(node).from_json(result)
            except ValueError as error:
                raise RunNotResumableError(
                    f"the saved result of node {node.id!r} in run {source.id} is invalid: {error}"
                ) from error
            execution = stderr = output = handles = bookkeeping = None
            subagents: list[tuple[SubagentRun, list[JsonObject]]] = []
            match saved.nodes[position]:
                case ToolNode():
                    execution = self.store.read_node_exec(source.id, node.id)
                    stderr = self.store.read_node_stderr(source.id, node.id)
                    if execution is None or stderr is None:
                        missing = "execution record" if execution is None else "stderr log"
                        raise RunNotResumableError(
                            f"run {source.id} has no saved {missing} for tool node {node.id!r}"
                        )
                case AuditNode():
                    output = self.store.node_output(source.id, node.id)
                    if output is None:
                        raise RunNotResumableError(
                            f"run {source.id} has no output folder for audit node {node.id!r}"
                        )
                    saved_handles = self.store.node_handles(source.id, node.id)
                    handles = saved_handles if saved_handles.is_file() else None
                    saved_bookkeeping = self.store.node_bookkeeping(source.id, node.id)
                    bookkeeping = saved_bookkeeping if saved_bookkeeping.is_dir() else None
                    subagents = [
                        (
                            record,
                            self.store.read_subagent_messages(source.id, node.id, record.number),
                        )
                        for record in self.store.list_subagents(source.id, node.id)
                    ]
                case AgentNode():
                    pass
            kept.append(
                _Kept(
                    rows[node.id],
                    result,
                    self.store.read_node_issues(source.id, node.id),
                    self.store.read_messages(source.id, node.id),
                    execution,
                    stderr,
                    output,
                    subagents,
                    handles,
                    bookkeeping,
                )
            )
        return kept

    def _copy_node(self, run_id: str, kept: _Kept) -> None:
        node_id = kept.row.node_id
        self.store.save_node_run(replace(kept.row, run_id=run_id))
        self.store.write_node_result(run_id, node_id, kept.result)
        if kept.issues:
            self.store.write_node_issues(run_id, node_id, kept.issues)
        self._copy_messages(run_id, kept)
        if kept.execution is not None:
            self.store.write_node_exec(run_id, node_id, kept.execution)
        if kept.stderr is not None:
            self.store.write_node_stderr(run_id, node_id, kept.stderr)
        if kept.output is not None:
            self.store.copy_node_output(kept.output, run_id, node_id)
        if kept.handles is not None:
            self.store.copy_node_handles(kept.handles, run_id, node_id)
        if kept.bookkeeping is not None:
            self.store.copy_node_bookkeeping(kept.bookkeeping, run_id, node_id)
        for record, messages in kept.subagents:
            self.store.save_subagent(run_id, node_id, record)
            for message in messages:
                self.store.append_subagent_message(run_id, node_id, record.number, message)

    def resume(self, run_id: str) -> Run:
        run = self.store.get_run(run_id)
        with self.store.hold_run(run):
            return self._resume(run)

    def _resume(self, run: Run) -> Run:
        run_id = run.id
        mark = chat_mark(run)
        if mark is not None and mark.kind is ChatKind.QUESTION:
            raise RunNotResumableError(
                f"run {run_id} is a question to node {mark.node_id!r} of run "
                f"{mark.source_run_id}, so it has nothing to resume. "
                f"Ask again from run {mark.source_run_id}."
            )
        try:
            flow = Flow.model_validate_json(self.store.read_flow(run_id))
        except FileNotFoundError:
            if mark is None:
                raise
            raise _no_new_result(run_id, mark) from None
        unresolved = self._steps(run.project, flow, resolve_from=len(flow.nodes))
        graph = self._graph(run_id, unresolved, Allowance())
        live = graph.get_state(_config(run_id)).values.get("_results", {})
        continue_from: RunnableConfig | None = None
        if mark is None:
            first = self._first_stale(unresolved, live)
        else:
            self._require_new_result(run_id, mark, unresolved, graph)
            first = self._first_stale(unresolved, live)
            first = len(unresolved) if first is None else first
            continue_from = _config(run_id)
        if first is None:
            raise RunNotResumableError(
                f"nothing to resume: run {run_id} has a valid result for every node"
            )
        self._refuse_erasing(run_id, unresolved[first:])
        steps = self._steps(run.project, flow, resolve_from=first)
        if continue_from is not None:
            self._mark_pending(run_id, steps[first:])
            run = replace(run, status=RunStatus.RUNNING, stop_reason=None, ended_at=None)
            self.store.save_run(run)
            return self._execute(run, steps, None, continue_from)
        fork = next(
            (
                snapshot
                for snapshot in graph.get_state_history(_config(run_id))
                if snapshot.next == (steps[first].node.id,)
            ),
            None,
        )
        if fork is None:
            raise RunNotResumableError(
                f"run {run_id} has no checkpoint before node {steps[first].node.id!r}"
            )
        self._mark_pending(run_id, steps[first:])
        run = replace(run, status=RunStatus.RUNNING, stop_reason=None, ended_at=None)
        self.store.save_run(run)
        return self._execute(run, steps, None, fork.config)

    def _refuse_erasing(self, run_id: str, steps: Sequence[Step]) -> None:
        """Refuse a resume that would run again a node that holds a person's message or a kept
        result, as running it again empties the node's folder."""
        rows = {row.node_id: row for row in self.store.list_node_runs(run_id)}
        for step in steps:
            if any(
                line.get("role") == "user"
                for line in self.store.read_messages(run_id, step.node.id)
            ):
                raise RunNotResumableError(
                    f"node {step.node.id!r} of run {run_id} holds a person's message, and a "
                    "resume would erase it. Start the chat again from the run it came from."
                )
            row = rows.get(step.node.id)
            if row is not None and holds_kept_result(
                row.status, self.store.read_node_result(run_id, step.node.id)
            ):
                raise RunNotResumableError(
                    f"node {step.node.id!r} of run {run_id} was stopped and kept its result as "
                    "incomplete, and a resume would erase it. Start a new run for a full audit."
                )

    def _require_new_result(
        self,
        run_id: str,
        mark: ChatMark,
        steps: Sequence[Step],
        graph: CompiledStateGraph[FlowState, None, FlowState, FlowState],
    ) -> None:
        """Only checkpoints that were saved count, as `get_state` also shows the writes of an
        `update_state` call whose checkpoint was never saved."""
        newest = next(iter(graph.get_state_history(_config(run_id))), None)
        saved = {} if newest is None else newest.values.get("_results", {})
        first = self._first_stale(steps, saved)
        if first is None:
            raise RunNotResumableError(
                f"nothing to resume: run {run_id} has a valid result for every node"
            )
        if mark.node_id not in [step.node.id for step in steps[:first]]:
            raise _no_new_result(run_id, mark)

    def _execute(
        self,
        run: Run,
        steps: Sequence[Step],
        graph_input: FlowState | None,
        config: RunnableConfig,
        allowance: Allowance | None = None,
    ) -> Run:
        status, reason = RunStatus.SUCCEEDED, None
        limit: UsageLimitError | None = None
        try:
            graph = self._graph(
                run.id, steps, allowance or Allowance(self.budget, book=self.spend_book)
            )
            graph.invoke(graph_input, config, durability="sync")
        except KeyboardInterrupt:
            status, reason = RunStatus.STOPPED, "interrupted"
        except (UsageLimitError, BudgetReachedError) as error:
            status, reason = RunStatus.STOPPED, str(error)
            limit = error if isinstance(error, UsageLimitError) else None
        except Exception as error:  # noqa: BLE001
            status, reason = RunStatus.FAILED, str(error)
        finished = replace(run, status=status, stop_reason=reason, ended_at=_now())
        self.store.save_run(finished)
        if limit is not None:
            self.observer(UsageLimitReached(limit.resets_at))
        return finished

    def _steps(self, project: str, flow: Flow, resolve_from: int) -> list[Step]:
        for index, node in enumerate(flow.nodes):
            problem = repeat_problem(index, node, self._schema(node))
            if problem:
                raise FlowLoadError(problem)
        source = self.store.source_dir(project)
        sandbox = SourceSandbox(source)
        steps: list[Step] = []
        for position, node in enumerate(flow.nodes):
            resolving = position >= resolve_from
            match node:
                case ToolNode():
                    if resolving:
                        self.tool_runner.prepare(node.tool)
                    steps.append(ToolStep(position, node, source))
                case AgentNode():
                    steps.append(
                        AgentStep(
                            position=position,
                            node=node,
                            spec=str(flow.model_for(node)),
                            resolved=self._resolve(node, flow.model_for(node))
                            if resolving
                            else None,
                            tools=build_tools(sandbox, node.tools),
                            source_lines=sandbox.line_count,
                        )
                    )
                case AuditNode():
                    if resolving:
                        self._check_audit(node)
                    steps.append(
                        AuditStep(
                            position=position,
                            node=node,
                            spec=str(node.model),
                            resolved=self._resolve(node, node.model) if resolving else None,
                            subagent_spec=str(node.model_for_subagents),
                            subagent=self._resolve(node, node.model_for_subagents)
                            if resolving
                            else None,
                            source=source,
                        )
                    )
        return steps

    def _check_audit(self, node: AuditNode) -> None:
        if self.agent_engine is None:
            raise ModelUnavailableError(
                f"audit node {node.id} cannot run: the engine was given no agent engine"
            )
        if self.skill_scripts is None:
            raise ToolUnavailableError(
                f"audit node {node.id} cannot run: the engine was given no skill scripts"
            )
        try:
            folder = skill_path(node.skill.name)
            bundled = skill_digest(folder)
        except SkillNotFoundError as error:
            raise FlowLoadError(f"audit node {node.id} cannot run: {error}") from error
        if bundled != node.skill.digest:
            raise FlowLoadError(
                f"audit node {node.id} was loaded with skill {node.skill.name} at digest "
                f"{node.skill.digest[:12]}, but the bundled skill is now at {bundled[:12]}. "
                "Start a new run with the current flow."
            )
        self.skill_scripts(folder).prepare()

    def _resolve(self, node: AgentNode | AuditNode, model: ModelSpec) -> Resolved:
        if node.effort is not None:
            model = model.model_copy(update={"effort": node.effort})
        price = self.prices.get(model.name)
        if price is None:
            raise ModelUnavailableError(
                f"node {node.id} uses {model}, which has no price in the model price data. "
                "muninn only runs models with a known price."
            )
        return Resolved(self.provider.chat_model(model), price)

    def _schema(self, node: Node) -> type[NodeResult]:
        try:
            return self.schemas[node.result_name]
        except KeyError:
            raise FlowLoadError(
                f"node {node.id}: unknown result schema {node.result_name!r}"
            ) from None

    def _first_stale(self, steps: Sequence[Step], results: Mapping[str, JsonObject]) -> int | None:
        for index, step in enumerate(steps):
            saved = results.get(step.node.id)
            if saved is None:
                return index
            try:
                self._schema(step.node).from_json(saved)
            except ValueError:
                return index
        return None

    def _mark_pending(self, run_id: str, steps: Sequence[Step]) -> None:
        for step in steps:
            self.store.reset_node(run_id, step.node.id)
            self.store.save_node_run(_pending(run_id, step))

    def _graph(
        self, run_id: str, steps: Sequence[Step], allowance: Allowance
    ) -> CompiledStateGraph[FlowState, None, FlowState, FlowState]:
        builder = StateGraph(FlowState)
        previous = START
        for step in steps:
            builder.add_node(step.node.id, self._node_function(run_id, step, len(steps), allowance))
            builder.add_edge(previous, step.node.id)
            previous = step.node.id
        builder.add_edge(previous, END)
        return builder.compile(checkpointer=self.checkpointer)

    def _node_function(
        self, run_id: str, step: Step, total: int, allowance: Allowance
    ) -> RunnableLambda[FlowState, dict[str, Any]]:
        match step:
            case AgentStep():
                return self._agent_function(run_id, step, total, allowance)
            case ToolStep():
                return self._tool_function(run_id, step, total)
            case AuditStep():
                return self._audit_function(run_id, step, total, allowance)

    def _tool_function(
        self, run_id: str, step: ToolStep, total: int
    ) -> RunnableLambda[FlowState, dict[str, Any]]:
        node = step.node

        def run_node(state: FlowState) -> dict[str, Any]:
            self.store.reset_node(run_id, node.id)
            started = _now()

            def record(status: NodeStatus, error: str | None = None) -> None:
                ended = None if status is NodeStatus.RUNNING else _now()
                self.store.save_node_run(
                    NodeRun(
                        run_id=run_id,
                        node_id=node.id,
                        position=step.position,
                        kind=node.kind,
                        status=status,
                        started_at=started,
                        ended_at=ended,
                        error=error,
                    )
                )
                if ended is not None:
                    self.observer(
                        NodeFinished(
                            node_id=node.id,
                            status=status,
                            seconds=(ended - started).total_seconds(),
                            input_tokens=0,
                            output_tokens=0,
                            tool_calls=0,
                            error=error,
                        )
                    )

            record(NodeStatus.RUNNING)
            self.observer(NodeStarted(node.id, step.position, total))
            try:
                execution = self.tool_runner.run(node.tool, step.source, run_id, node.id)
                self.store.write_node_exec(run_id, node.id, _execution_record(execution))
                self.store.write_node_stderr(run_id, node.id, execution.stderr)
                result = tool_output(node.tool, execution).to_json()
                self.store.write_node_result(run_id, node.id, result)
            except KeyboardInterrupt:
                record(NodeStatus.FAILED, "interrupted")
                raise
            except Exception as error:
                record(NodeStatus.FAILED, str(error))
                raise NodeFailedError(node.id, str(error)) from error
            record(NodeStatus.SUCCEEDED)
            return {"_results": {node.id: result}, "_issues": {node.id: []}}

        return RunnableLambda(run_node, name=node.id)

    def _agent_function(
        self, run_id: str, step: AgentStep, total: int, allowance: Allowance
    ) -> RunnableLambda[FlowState, dict[str, Any]]:
        node = step.node
        schema = self._schema(node)

        def work(
            state: FlowState, chat: ChatModel, transcript: Transcript
        ) -> tuple[JsonObject, list[JsonObject]]:
            answer = _run_passes(
                AgentTask(node, schema, state["_results"], state["_issues"], step.source_lines),
                chat,
                step.tools,
                transcript,
            )
            return answer.result, [issue.to_json() for issue in answer.issues]

        return self._model_function(run_id, step, total, allowance, work)

    def _audit_function(
        self, run_id: str, step: AuditStep, total: int, allowance: Allowance
    ) -> RunnableLambda[FlowState, dict[str, Any]]:
        node = step.node

        def work(
            state: FlowState, chat: ChatModel, transcript: Transcript
        ) -> tuple[JsonObject, list[JsonObject]]:
            if self.agent_engine is None or self.skill_scripts is None:
                raise NodeFailedError(node.id, "the engine cannot run audit nodes")
            if step.subagent is None:
                raise NodeFailedError(node.id, "no model was resolved for the sub-agents")
            skill = skill_path(node.skill.name)
            run = self.store.get_run(run_id)
            task = AuditTask(
                node=node,
                chat=chat,
                subagent_model=SubagentModel(
                    step.subagent_spec, step.subagent.chat, step.subagent.price
                ),
                repo=run.project,
                source_ref=run.source_snapshot,
                source=step.source,
                skill=skill,
                output=self.store.fresh_node_output(run_id, node.id),
                handles=self.store.node_handles(run_id, node.id),
                bookkeeping_dir=self.store.node_bookkeeping(run_id, node.id),
            )
            result = run_audit(
                task,
                self.agent_engine,
                self.skill_scripts(skill),
                transcript,
                partial(self.store.save_subagent, run_id, node.id),
                lambda kept: self.store.write_node_result(run_id, node.id, kept.to_json()),
            )
            return result.to_json(), []

        return self._model_function(run_id, step, total, allowance, work)

    def _model_function(
        self, run_id: str, step: ModelStep, total: int, allowance: Allowance, work: NodeWork
    ) -> RunnableLambda[FlowState, dict[str, Any]]:
        node = step.node

        def run_node(state: FlowState) -> dict[str, Any]:
            resolved = step.resolved
            if resolved is None:
                raise NodeFailedError(node.id, "no model was resolved for this node")
            chat = resolved.chat
            self.store.reset_node(run_id, node.id)
            transcript = Transcript(self.store, run_id, node.id, resolved.price, self.observer)
            transcript.usage = chat.usage
            transcript.allowance = allowance.paid_by(_payer(step.spec, chat, run_id, node.id))
            started = _now()

            def record(status: NodeStatus, error: str | None = None, issues: int = 0) -> None:
                ended = None if status is NodeStatus.RUNNING else _now()
                self.store.save_node_run(
                    NodeRun(
                        run_id=run_id,
                        node_id=node.id,
                        position=step.position,
                        kind=node.kind,
                        status=status,
                        started_at=started,
                        ended_at=ended,
                        model=step.spec,
                        billing=chat.billing,
                        input_tokens=transcript.input_tokens,
                        output_tokens=transcript.output_tokens,
                        cost_usd=transcript.cost_usd,
                        tool_calls=transcript.tool_calls,
                        error=error,
                    )
                )
                if ended is not None:
                    self.observer(
                        NodeFinished(
                            node_id=node.id,
                            status=status,
                            seconds=(ended - started).total_seconds(),
                            input_tokens=transcript.input_tokens,
                            output_tokens=transcript.output_tokens,
                            tool_calls=transcript.tool_calls,
                            error=error,
                            usage=transcript.usage(),
                            issues=issues,
                        )
                    )

            record(NodeStatus.RUNNING)
            self.observer(NodeStarted(node.id, step.position, total))
            try:
                result, issues = work(state, chat, transcript)
                if issues:
                    self.store.write_node_issues(run_id, node.id, issues)
                self.store.write_node_result(run_id, node.id, result)
            except KeyboardInterrupt:
                record(NodeStatus.FAILED, "interrupted")
                raise
            except (UsageLimitError, BudgetReachedError) as error:
                record(NodeStatus.FAILED, str(error))
                raise
            except Exception as error:
                record(NodeStatus.FAILED, str(error))
                raise NodeFailedError(node.id, str(error)) from error
            record(NodeStatus.SUCCEEDED, issues=len(issues))
            return {"_results": {node.id: result}, "_issues": {node.id: issues}}

        return RunnableLambda(run_node, name=node.id)


def _pending(run_id: str, step: Step) -> NodeRun:
    match step:
        case AgentStep() | AuditStep():
            return NodeRun(
                run_id=run_id,
                node_id=step.node.id,
                position=step.position,
                kind=step.node.kind,
                status=NodeStatus.PENDING,
                model=step.spec,
                billing=step.resolved.chat.billing if step.resolved else None,
            )
        case ToolStep():
            return NodeRun(
                run_id=run_id,
                node_id=step.node.id,
                position=step.position,
                kind=step.node.kind,
                status=NodeStatus.PENDING,
            )


def _payer(spec: str, chat: ChatModel, run_id: str, node_id: str) -> Payer:
    return Payer(ModelSpec.parse(spec).provider, chat.billing, run_id, node_id)


def _execution_record(execution: ToolExecution) -> JsonObject:
    return {
        "argv": execution.argv,
        "image": execution.image,
        "image_id": execution.image_id,
        "exit_code": execution.exit_code,
        "seconds": execution.seconds,
        "problem": execution.problem,
    }


def _run_passes(
    task: AgentTask, chat: ChatModel, tools: Sequence[BaseTool], transcript: Transcript
) -> AgentAnswer:
    answer = run_agent(task, chat.model, tools, transcript, chat.structured_output)
    repeat = task.node.repeat
    if repeat == 1:
        return answer
    merged = task.schema.from_json(answer.result)

    def in_source(cited: Evidence) -> bool:
        return is_in_source(cited, task.source_lines)

    for number in range(2, repeat + 1):
        transcript.begin_pass(number, repeat)
        later = run_agent(task, chat.model, tools, transcript, chat.structured_output)
        merged = merged.with_later_pass(task.schema.from_json(later.result), in_source)
    return AgentAnswer(merged.to_json(), check_result(merged, task.earlier, task.source_lines))


def _config(run_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": run_id}}
