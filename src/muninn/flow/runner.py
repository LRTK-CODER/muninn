from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated, Any, TypedDict

from langchain_core.runnables import RunnableConfig, RunnableLambda
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from muninn.core.checks import SourceLines
from muninn.core.errors import (
    FlowLoadError,
    ModelUnavailableError,
    RunNotResumableError,
    UsageLimitError,
)
from muninn.core.flow import AgentNode, Flow, ModelSpec
from muninn.core.models import (
    JsonObject,
    NodeRun,
    NodeStatus,
    Project,
    Run,
    RunStatus,
    new_run_id,
)
from muninn.core.ports import RunStore
from muninn.core.pricing import Price
from muninn.core.results import RESULT_SCHEMAS, NodeResult
from muninn.flow.agent import AgentTask, run_agent
from muninn.flow.ports import (
    ChatModel,
    ModelProvider,
    NodeFinished,
    NodeStarted,
    RunObserver,
    ignore_events,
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


@dataclass(frozen=True, slots=True)
class Resolved:
    chat: ChatModel
    price: Price


@dataclass(frozen=True, slots=True)
class Step:
    position: int
    node: AgentNode
    spec: str
    resolved: Resolved | None
    tools: list[BaseTool]
    source_lines: SourceLines


@dataclass(frozen=True, slots=True)
class Engine:
    store: RunStore
    provider: ModelProvider
    checkpointer: BaseCheckpointSaver[Any]
    schemas: Mapping[str, type[NodeResult]] = field(default_factory=lambda: RESULT_SCHEMAS)
    observer: RunObserver = ignore_events
    prices: Mapping[str, Price] = field(kw_only=True)

    def start(self, project: Project, flow: Flow) -> Run:
        steps = self._steps(project.name, flow, resolve_from=0)
        text = flow.model_dump_json(indent=2)
        run = Run(
            id=new_run_id(_now()),
            project=project.name,
            flow_name=flow.name,
            flow_sha256=sha256(text.encode()).hexdigest(),
            source_snapshot=project.source_snapshot,
            status=RunStatus.RUNNING,
            started_at=_now(),
        )
        with self.store.hold_run(run):
            self.store.save_run(run)
            self.store.write_flow(run.id, text)
            self._mark_pending(run.id, steps)
            return self._execute(run, steps, {"_results": {}, "_issues": {}}, _config(run.id))

    def resume(self, run_id: str) -> Run:
        run = self.store.get_run(run_id)
        with self.store.hold_run(run):
            return self._resume(run)

    def _resume(self, run: Run) -> Run:
        run_id = run.id
        flow = Flow.model_validate_json(self.store.read_flow(run_id))
        unresolved = self._steps(run.project, flow, resolve_from=len(flow.nodes))
        graph = self._graph(run_id, unresolved)
        results = graph.get_state(_config(run_id)).values.get("_results", {})
        first = self._first_stale(unresolved, results)
        if first is None:
            raise RunNotResumableError(
                f"nothing to resume: run {run_id} has a valid result for every node"
            )
        steps = self._steps(run.project, flow, resolve_from=first)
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

    def _execute(
        self, run: Run, steps: Sequence[Step], graph_input: FlowState | None, config: RunnableConfig
    ) -> Run:
        status, reason = RunStatus.SUCCEEDED, None
        try:
            self._graph(run.id, steps).invoke(graph_input, config, durability="sync")
        except KeyboardInterrupt:
            status, reason = RunStatus.STOPPED, "interrupted"
        except UsageLimitError as error:
            status, reason = RunStatus.STOPPED, str(error)
        except Exception as error:  # noqa: BLE001
            status, reason = RunStatus.FAILED, str(error)
        finished = replace(run, status=status, stop_reason=reason, ended_at=_now())
        self.store.save_run(finished)
        return finished

    def _steps(self, project: str, flow: Flow, resolve_from: int) -> list[Step]:
        sandbox = SourceSandbox(self.store.source_dir(project))
        return [
            Step(
                position=position,
                node=node,
                spec=str(flow.model_for(node)),
                resolved=self._resolve(node, flow.model_for(node))
                if position >= resolve_from
                else None,
                tools=build_tools(sandbox, node.tools),
                source_lines=sandbox.line_count,
            )
            for position, node in enumerate(flow.nodes)
        ]

    def _resolve(self, node: AgentNode, model: ModelSpec) -> Resolved:
        price = self.prices.get(model.name)
        if price is None:
            raise ModelUnavailableError(
                f"node {node.id} uses {model}, which has no price in the model price data. "
                "muninn only runs models with a known price."
            )
        return Resolved(self.provider.chat_model(model), price)

    def _schema(self, node: AgentNode) -> type[NodeResult]:
        try:
            return self.schemas[node.output]
        except KeyError:
            raise FlowLoadError(f"node {node.id}: unknown result schema {node.output!r}") from None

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
            self.store.save_node_run(
                NodeRun(
                    run_id=run_id,
                    node_id=step.node.id,
                    position=step.position,
                    kind=step.node.kind,
                    status=NodeStatus.PENDING,
                    model=step.spec,
                    billing=step.resolved.chat.billing if step.resolved else None,
                )
            )

    def _graph(
        self, run_id: str, steps: Sequence[Step]
    ) -> CompiledStateGraph[FlowState, None, FlowState, FlowState]:
        builder = StateGraph(FlowState)
        previous = START
        for step in steps:
            builder.add_node(step.node.id, self._node_function(run_id, step, len(steps)))
            builder.add_edge(previous, step.node.id)
            previous = step.node.id
        builder.add_edge(previous, END)
        return builder.compile(checkpointer=self.checkpointer)

    def _node_function(
        self, run_id: str, step: Step, total: int
    ) -> RunnableLambda[FlowState, dict[str, Any]]:
        node = step.node
        schema = self._schema(node)

        def run_node(state: FlowState) -> dict[str, Any]:
            resolved = step.resolved
            if resolved is None:
                raise NodeFailedError(node.id, "no model was resolved for this node")
            chat = resolved.chat
            self.store.reset_node(run_id, node.id)
            transcript = Transcript(self.store, run_id, node.id, resolved.price, self.observer)
            transcript.usage = chat.usage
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
                answer = run_agent(
                    AgentTask(node, schema, state["_results"], state["_issues"], step.source_lines),
                    chat.model,
                    step.tools,
                    transcript,
                    chat.structured_output,
                )
                issues = [issue.to_json() for issue in answer.issues]
                if issues:
                    self.store.write_node_issues(run_id, node.id, issues)
                self.store.write_node_result(run_id, node.id, answer.result)
            except KeyboardInterrupt:
                record(NodeStatus.FAILED, "interrupted")
                raise
            except UsageLimitError as error:
                record(NodeStatus.FAILED, str(error))
                raise
            except Exception as error:
                record(NodeStatus.FAILED, str(error))
                raise NodeFailedError(node.id, str(error)) from error
            record(NodeStatus.SUCCEEDED, issues=len(issues))
            return {"_results": {node.id: answer.result}, "_issues": {node.id: issues}}

        return RunnableLambda(run_node, name=node.id)


def _config(run_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": run_id}}
