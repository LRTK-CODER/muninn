import json
import math
import re
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    ValidationError,
    model_validator,
)

from muninn.core.errors import FlowLoadError, SkillNotFoundError
from muninn.core.results import RESULT_SCHEMAS, AuditOutput, NodeResult, ToolOutput
from muninn.core.skills import skill_digest, skill_path
from muninn.core.tool_definition import ToolDefinition, load_tool

PROVIDERS = ("anthropic", "openai", "codex")
TOOL_NAMES = ("list_files", "read_file", "grep")
MAX_REPEAT = 5
MAX_SUBAGENTS = 16
MAX_CRITIC_ROUNDS = 5
NODE_KINDS = ("agent", "tool", "audit")
TEXT_FILES = {"agent": "prompt", "audit": "task"}

type Effort = Literal["low", "medium", "high", "xhigh"]

BUNDLED_FLOWS = Path(__file__).resolve().parents[1] / "flows"

_NODE_ID = re.compile(r"[a-z][a-z0-9-]{0,63}")


def _node_id(value: str) -> str:
    if not _NODE_ID.fullmatch(value):
        raise ValueError(f"{value!r} must be 1-64 characters matching [a-z][a-z0-9-]*")
    return value


def _model_spec(value: str) -> str:
    ModelSpec.parse(value)
    return value


class ModelSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: str
    name: str
    effort: Effort | None = None

    @classmethod
    def parse(cls, value: str) -> Self:
        provider, separator, name = value.partition(":")
        if not separator or not name or provider not in PROVIDERS:
            raise ValueError(
                f"{value!r} must look like provider:model, with provider one of "
                f"{', '.join(PROVIDERS)}"
            )
        return cls(provider=provider, name=name)

    def __str__(self) -> str:
        return f"{self.provider}:{self.name}"


class AgentNode(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Annotated[str, AfterValidator(_node_id)]
    kind: Literal["agent"]
    prompt: str
    tools: list[Literal["list_files", "read_file", "grep"]] = Field(default_factory=list)
    output: str
    model: Annotated[str, AfterValidator(_model_spec)] | None = None
    effort: Effort | None = Field(default=None, exclude_if=lambda value: value is None)
    repeat: int = Field(
        default=1, strict=True, ge=1, le=MAX_REPEAT, exclude_if=lambda value: value == 1
    )

    @property
    def result_name(self) -> str:
        return self.output

    @property
    def passes(self) -> int:
        return self.repeat


class ToolNode(BaseModel):
    """A node that runs a tool in a container. `tool` holds the definition the flow file names."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Annotated[str, AfterValidator(_node_id)]
    kind: Literal["tool"]
    tool: ToolDefinition

    @property
    def result_name(self) -> str:
        return ToolOutput.name

    @property
    def passes(self) -> int:
        return 1


def _parsed_model_spec(value: object) -> object:
    if isinstance(value, str):
        return ModelSpec.parse(value)
    if isinstance(value, ModelSpec):
        return value
    raise ValueError("must look like provider:model")


type ModelSpecText = Annotated[
    ModelSpec, BeforeValidator(_parsed_model_spec), PlainSerializer(str, return_type=str)
]


class SkillRef(BaseModel):
    """A bundled skill and the digest of its files when the flow was loaded."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    digest: str


class AuditNode(BaseModel):
    """A main agent that follows a bundled skill and starts read-only sub-agents.

    `task` holds the text of the task file the flow file names, and `skill` the skill it names.
    `effort` is the reasoning effort muninn asks the model for, on the main agent and on its
    sub-agents. Without it each provider keeps its own default.
    `critic_rounds` is how many times muninn sends an audit back to the main agent after its own
    final coverage critic did not accept the coverage. With 0, muninn runs no critic.
    `bookkeeping` says who keeps coverage-ledger.json and findings.json: the main agent, which
    writes them as files, or muninn, whose tools make every change and save only what the skill's
    validators accept.
    `hunting_minutes` is when muninn ends the hunt of the audit, counted from the start of the
    node. It needs `bookkeeping: muninn`, because muninn can only defer the units it keeps.
    `hunters` says who starts the hunters: the main agent, with spawn_subagent, or muninn, which
    starts one for each planned unit when the agent calls hunt_units. It needs
    `bookkeeping: muninn`, because muninn can only hand out the units it keeps.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Annotated[str, AfterValidator(_node_id)]
    kind: Literal["audit"]
    model: ModelSpecText
    effort: Effort | None = Field(default=None, exclude_if=lambda value: value is None)
    skill: SkillRef
    task: str
    max_subagents: int = Field(default=4, strict=True, ge=1, le=MAX_SUBAGENTS)
    critic_rounds: int = Field(
        default=0, strict=True, ge=0, le=MAX_CRITIC_ROUNDS, exclude_if=lambda value: value == 0
    )
    subagent_model: ModelSpecText | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    bookkeeping: Literal["agent", "muninn"] = Field(
        default="agent", exclude_if=lambda value: value == "agent"
    )
    hunting_minutes: float | None = Field(
        default=None, strict=True, gt=0, allow_inf_nan=False, exclude_if=lambda value: value is None
    )
    hunters: Literal["agent", "muninn"] = Field(
        default="agent", exclude_if=lambda value: value == "agent"
    )

    @model_validator(mode="after")
    def _hunters_need_muninn_bookkeeping(self) -> Self:
        if self.hunters == "muninn" and self.bookkeeping != "muninn":
            raise ValueError(
                "hunters: muninn needs bookkeeping: muninn on the same node; either set "
                "bookkeeping: muninn or remove hunters"
            )
        return self

    @model_validator(mode="after")
    def _hunting_needs_muninn_bookkeeping(self) -> Self:
        if self.hunting_minutes is not None and self.bookkeeping != "muninn":
            raise ValueError(
                "hunting_minutes needs bookkeeping: muninn on the same node; either set "
                "bookkeeping: muninn or remove hunting_minutes"
            )
        return self

    @property
    def result_name(self) -> str:
        return AuditOutput.name

    @property
    def model_for_subagents(self) -> ModelSpec:
        return self.subagent_model or self.model

    @property
    def passes(self) -> int:
        return 1


type Node = Annotated[AgentNode | ToolNode | AuditNode, Field(discriminator="kind")]


class Flow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    model: Annotated[str, AfterValidator(_model_spec)]
    nodes: list[Node] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_node_ids(self) -> Self:
        seen: set[str] = set()
        for node in self.nodes:
            if node.id in seen:
                raise ValueError(f"duplicate node id {node.id!r}")
            seen.add(node.id)
        return self

    @property
    def agent_nodes(self) -> list[AgentNode]:
        return [node for node in self.nodes if isinstance(node, AgentNode)]

    def model_for(self, node: AgentNode | AuditNode) -> ModelSpec:
        if isinstance(node, AuditNode):
            return node.model
        return ModelSpec.parse(node.model or self.model)


def flow_text(flow: Flow) -> str:
    return flow.model_dump_json(indent=2)


def flow_digest(flow: Flow) -> str:
    return sha256(flow_text(flow).encode()).hexdigest()


def rerun_flow(saved: Flow, flow: Flow, index: int) -> Flow:
    earlier = [
        _as_ran(was, saved.model, flow.model) if was.id == node.id else node
        for was, node in zip(saved.nodes, flow.nodes[:index], strict=False)
    ]
    return flow.model_copy(update={"nodes": [*earlier, *flow.nodes[len(earlier) :]]})


def _as_ran(node: Node, saved_model: str, new_model: str) -> Node:
    if isinstance(node, AgentNode) and node.model is None and saved_model != new_model:
        return node.model_copy(update={"model": saved_model})
    return node


def flow_differences(old: Flow, new: Flow) -> list[str]:
    differences = _field_differences("flow", old, new, skip={"nodes", "model"})
    before = {node.id: node for node in old.nodes}
    after = {node.id: node for node in new.nodes}
    differences += [f"node {node_id} removed" for node_id in before if node_id not in after]
    for node_id, node in after.items():
        if node_id in before:
            differences += _node_differences(old, before[node_id], new, node)
        else:
            differences.append(f"node {node_id} added")
    kept_before = [node_id for node_id in before if node_id in after]
    kept_after = [node_id for node_id in after if node_id in before]
    if kept_before != kept_after:
        differences.append(f"node order {', '.join(kept_before)} -> {', '.join(kept_after)}")
    return differences


def _node_differences(old: Flow, was: Node, new: Flow, now: Node) -> list[str]:
    if was.kind != now.kind:
        return [f"{now.id}: kind {was.kind} -> {now.kind}"]
    differences = _field_differences(now.id, was, now, skip={"id", "model", "tool", "skill"})
    match was, now:
        case AgentNode(), AgentNode():
            before, after = was.model or old.model, now.model or new.model
            if before != after:
                differences.append(f"{now.id}: model {before} -> {after}")
        case ToolNode(), ToolNode():
            differences += _field_differences(f"{now.id}: tool", was.tool, now.tool, skip=set())
        case AuditNode(), AuditNode():
            if was.model != now.model:
                differences.append(f"{now.id}: model {was.model} -> {now.model}")
            if was.skill.name != now.skill.name:
                differences.append(f"{now.id}: skill {was.skill.name} -> {now.skill.name}")
            elif was.skill.digest != now.skill.digest:
                differences.append(f"{now.id}: skill {now.skill.name} changed")
    return differences


def _field_differences(scope: str, old: BaseModel, new: BaseModel, skip: set[str]) -> list[str]:
    differences: list[str] = []
    for field in type(old).model_fields:
        before, after = getattr(old, field), getattr(new, field)
        if field in skip or before == after:
            continue
        if field in TEXT_FILES.values():
            differences.append(f"{scope}: {field} changed")
        else:
            differences.append(f"{scope}: {field} {_shown(before)} -> {_shown(after)}")
    return differences


def _shown(value: object) -> str:
    if isinstance(value, list):
        return ", ".join(_item(str(item)) for item in value) or "none"
    return str(value)


def _item(text: str) -> str:
    plain = text and "," not in text and '"' not in text and not any(map(str.isspace, text))
    return text if plain else json.dumps(text)


def bundled_flow_names() -> list[str]:
    return sorted(
        entry.name for entry in BUNDLED_FLOWS.glob("*") if (entry / "flow.yaml").is_file()
    )


def resolve_flow(reference: str) -> Path:
    """Turn a --flow value into a flow file. A file path wins over a bundled name."""
    path = Path(reference)
    if path.is_file():
        return path.resolve()
    if reference in bundled_flow_names():
        return BUNDLED_FLOWS / reference / "flow.yaml"
    names = ", ".join(bundled_flow_names()) or "none"
    raise FlowLoadError(f"{reference!r} is not a flow file or a bundled flow; bundled: {names}")


def load_flow(  # noqa: PLR0913
    path: Path,
    schemas: dict[str, type[NodeResult]] | None = None,
    repeat: int | None = None,
    tools_dir: Path | None = None,
    hunting_minutes: float | None = None,
    from_node: str | None = None,
) -> Flow:
    """Read a flow file. Tool nodes name a tool, found in `tools_dir` and then among the tools
    bundled with muninn. Audit nodes name a bundled skill."""
    known = RESULT_SCHEMAS if schemas is None else schemas
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise FlowLoadError(f"cannot read flow {path}: {error}") from error
    raw = _inline_skills(_inline_tools(_inline_prompts(raw, path.parent), path, tools_dir), path)
    try:
        flow = Flow.model_validate(raw)
    except ValidationError as error:
        raise FlowLoadError(_describe(path, error)) from error
    for index, node in enumerate(flow.nodes):
        if node.result_name not in known:
            raise FlowLoadError(
                f"{path}: nodes.{index}.output: unknown result schema {node.result_name!r}, "
                f"known: {', '.join(sorted(known))}"
            )
        problem = repeat_problem(index, node, known[node.result_name])
        if problem:
            raise FlowLoadError(f"{path}: {problem}")
    if repeat is not None:
        flow = with_repeat(flow, repeat, known)
    return (
        flow if hunting_minutes is None else with_hunting_minutes(flow, hunting_minutes, from_node)
    )


def with_repeat(flow: Flow, repeat: int, known: dict[str, type[NodeResult]]) -> Flow:
    if type(repeat) is not int or not 1 <= repeat <= MAX_REPEAT:
        raise FlowLoadError(f"--repeat must be from 1 to {MAX_REPEAT}, not {repeat}")
    mergeable = {node.id for node in flow.nodes if known[node.result_name].merges_passes}
    if not mergeable:
        raise FlowLoadError(
            f"--repeat needs a node whose results can be merged across passes, "
            f"and flow {flow.name!r} has none"
        )
    nodes = [
        node.model_copy(update={"repeat": repeat})
        if isinstance(node, AgentNode) and node.id in mergeable
        else node
        for node in flow.nodes
    ]
    return flow.model_copy(update={"nodes": nodes})


def with_hunting_minutes(flow: Flow, minutes: float, from_node: str | None = None) -> Flow:
    """Set `hunting_minutes` of every audit node, or with 0 take it off every audit node.
    With `from_node`, only the audit nodes from that node on are changed and checked. A node
    that the flow does not have changes nothing, and the engine reports it."""
    if (
        isinstance(minutes, bool)
        or not isinstance(minutes, int | float)
        or not math.isfinite(minutes)
        or minutes < 0
    ):
        raise FlowLoadError(
            f"--hunting-minutes must be 0 or a number of minutes above 0, not {minutes}"
        )
    ids = [node.id for node in flow.nodes]
    if from_node is not None and from_node not in ids:
        return flow
    first = 0 if from_node is None else ids.index(from_node)
    if not any(isinstance(node, AuditNode) for node in flow.nodes[first:]):
        reached = "" if from_node is None else f" from {from_node!r} on"
        raise FlowLoadError(
            f"--hunting-minutes needs an audit node{reached}, and flow {flow.name!r} has none"
        )
    nodes: list[AgentNode | ToolNode | AuditNode] = list(flow.nodes[:first])
    for node in flow.nodes[first:]:
        if not isinstance(node, AuditNode):
            nodes.append(node)
            continue
        if minutes > 0 and node.bookkeeping != "muninn":
            raise FlowLoadError(
                f"--hunting-minutes needs bookkeeping: muninn on audit node {node.id!r}, "
                "because muninn can only defer the units it keeps; 0 turns the hunting time off"
            )
        data = node.model_dump()
        data.pop("hunting_minutes", None)
        if minutes > 0:
            data["hunting_minutes"] = float(minutes)
        nodes.append(AuditNode.model_validate(data))
    return flow.model_copy(update={"nodes": nodes})


def repeat_problem(index: int, node: Node, schema: type[NodeResult]) -> str | None:
    if node.passes > 1 and not schema.merges_passes:
        return (
            f"nodes.{index}.repeat: node {node.id!r} has repeat {node.passes}, but "
            f"its output {node.result_name!r} cannot merge the results of several passes"
        )
    return None


def _inline_prompts(raw: Any, base: Path) -> Any:
    if not isinstance(raw, dict) or not isinstance(raw.get("nodes"), list):
        return raw
    nodes: list[Any] = []
    for index, node in enumerate(raw["nodes"]):
        kind = node.get("kind") if isinstance(node, dict) else None
        name = TEXT_FILES.get(kind) if isinstance(kind, str) else None
        if name is not None and isinstance(node.get(name), str):
            text_path = base / node[name]
            try:
                node = {**node, name: text_path.read_text(encoding="utf-8")}  # noqa: PLW2901
            except OSError as error:
                raise FlowLoadError(
                    f"{base}: nodes.{index}.{name}: cannot read {text_path}: {error}"
                ) from error
        nodes.append(node)
    return {**raw, "nodes": nodes}


def _inline_tools(raw: Any, path: Path, tools_dir: Path | None) -> Any:
    if not isinstance(raw, dict) or not isinstance(raw.get("nodes"), list):
        return raw
    nodes: list[Any] = []
    for index, node in enumerate(raw["nodes"]):
        if isinstance(node, dict) and node.get("kind") == "tool" and "tool" in node:
            if not isinstance(node["tool"], str):
                raise FlowLoadError(f"{path}: nodes.{index}.tool: must be the name of a tool")
            try:
                definition = load_tool(node["tool"], tools_dir)
            except FlowLoadError as error:
                raise FlowLoadError(f"{path}: nodes.{index}.tool: {error}") from error
            node = {**node, "tool": definition.model_dump()}  # noqa: PLW2901
        nodes.append(node)
    return {**raw, "nodes": nodes}


def _inline_skills(raw: Any, path: Path) -> Any:
    if not isinstance(raw, dict) or not isinstance(raw.get("nodes"), list):
        return raw
    nodes: list[Any] = []
    for index, node in enumerate(raw["nodes"]):
        if isinstance(node, dict) and node.get("kind") == "audit" and "skill" in node:
            if not isinstance(node["skill"], str):
                raise FlowLoadError(f"{path}: nodes.{index}.skill: must be the name of a skill")
            try:
                folder = skill_path(node["skill"])
            except SkillNotFoundError as error:
                raise FlowLoadError(f"{path}: nodes.{index}.skill: {error}") from error
            node = {**node, "skill": {"name": node["skill"], "digest": skill_digest(folder)}}  # noqa: PLW2901
        nodes.append(node)
    return {**raw, "nodes": nodes}


def _describe(path: Path, error: ValidationError) -> str:
    lines = [f"invalid flow {path}"]
    for item in error.errors():
        location = ".".join(str(part) for part in _file_location(item["loc"])) or "(flow)"
        lines.append(f"  {location}: {item['msg']}")
    return "\n".join(lines)


def _file_location(location: tuple[int | str, ...]) -> tuple[int | str, ...]:
    """The place in the flow file, without the node kind that pydantic adds after the index."""
    if len(location) > 2 and location[0] == "nodes" and location[2] in NODE_KINDS:
        return (*location[:2], *location[3:])
    return location
