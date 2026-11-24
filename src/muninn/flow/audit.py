import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from muninn.core.errors import BudgetReachedError, ModelCallError, UsageLimitError
from muninn.core.flow import AuditNode
from muninn.core.results import AuditOutput
from muninn.flow.audit_check import check_audit_output
from muninn.flow.folders import (
    Attachment,
    Folders,
    Root,
    attached_text,
    read_tools,
    write_tools,
)
from muninn.flow.ports import AgentEngine, AgentSpec, CallSource, ChatModel, SkillScripts
from muninn.flow.tools import SandboxError
from muninn.flow.transcript import Transcript

MAIN = "main"
SPAWN_TOOL = "spawn_subagent"
MAX_ERROR_CHARACTERS = 500

type Role = Literal["research", "general"]

ROLE_WORK: Mapping[Role, str] = {
    "research": "you explore the source in focus and check facts",
    "general": "you investigate broadly",
}

MAIN_INSTRUCTIONS = """\
You are the main agent of a security audit that muninn runs. Follow the skill in {skill}, \
starting with {skill}/SKILL.md.

You see three folders, and no other path exists:
- /target holds the project source. It is read-only.
- {skill} holds the skill. It is read-only.
- /output is your output folder. Only you can write there.

You have no shell, and no code runs. Your tools:
- list_files, read_file and grep read the three folders.
- write_file writes a whole file under /output, and edit_file replaces one exact text in a file \
under /output.
- spawn_subagent starts a sub-agent with a role, research or general, and a prompt. Attach files \
or line ranges to it, and muninn appends their text to the prompt unchanged. A sub-agent starts \
with no other context, can only read the three folders, cannot write files or start sub-agents, \
and returns its result as text. The spawn_subagent calls of one reply run at the same time, at \
most {limit} at once."""

SUBAGENT_INSTRUCTIONS = """\
You are a {role} sub-agent of a security audit that muninn runs: {work}. The main agent wrote \
your task.

You see three folders, all read-only, and no other path exists:
- /target holds the project source.
- {skill} holds the audit skill.
- /output holds the main agent's output.

You have no shell, and no code runs. Your tools are list_files, read_file and grep. You cannot \
write files or start sub-agents. Reply with your result as text: the main agent reads only your \
last reply."""


@dataclass(frozen=True, slots=True)
class AuditTask:
    """One start of an audit node: the node, its model, and the host folders of its three roots."""

    node: AuditNode
    chat: ChatModel
    source: Path
    skill: Path
    output: Path

    @property
    def skill_root(self) -> str:
        return f"/skills/{self.node.skill.name}"

    def folders(self, *, output_writable: bool) -> Folders:
        return Folders(
            [
                Root("/target", self.source, writable=False),
                Root(self.skill_root, self.skill, writable=False),
                Root("/output", self.output, writable=output_writable),
            ]
        )


class AuditOutputRefusedError(Exception):
    """The output folder of a finished audit did not pass muninn's check."""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = list(problems)
        listed = "\n".join(f"- {problem}" for problem in self.problems)
        super().__init__(f"the audit output did not pass muninn's check:\n{listed}")


class SubagentFailedError(Exception):
    pass


class SpawnArguments(BaseModel):
    role: Role = Field(
        description="research for focused source exploration and fact checks, general for broad "
        "investigation."
    )
    prompt: str = Field(description="Everything the sub-agent needs to know to do its task.")
    attachments: list[Attachment] = Field(
        default_factory=list,
        description="Files, or line ranges of files, under the three folders. muninn appends "
        "their text to the prompt unchanged.",
    )


def run_audit(
    task: AuditTask, engine: AgentEngine, scripts: SkillScripts, transcript: Transcript
) -> AuditOutput:
    """Run the main agent until it stops, then check the output folder it wrote."""
    meter = _Meter(transcript)
    subagents = _Subagents(task, engine, meter)
    folders = task.folders(output_writable=True)
    instructions = MAIN_INSTRUCTIONS.format(skill=task.skill_root, limit=task.node.max_subagents)
    tools = [*read_tools(folders), *write_tools(folders), subagents.tool()]
    engine.open(AgentSpec(MAIN, task.chat, instructions, tools), meter).send(task.node.task)
    check = check_audit_output(task.output, scripts)
    if check.problems or check.run_status is None:
        raise AuditOutputRefusedError(check.problems)
    return AuditOutput(
        run_status=check.run_status,
        incomplete_reason=check.incomplete_reason,
        records=check.records,
        subagents=subagents.started,
        ledger=check.ledger,
        findings=check.findings,
        files=_files(task.output),
    )


class _Meter:
    """The node's ModelCalls. It checks the allowance before every call, counts every reply into
    the node's totals, and records the main conversation, each message once and in order.

    Sub-agents call it from their own threads, so one lock guards all of it. Once a sub-agent has
    failed, it refuses every later call of the node.
    """

    def __init__(self, transcript: Transcript) -> None:
        self._transcript = transcript
        self._lock = threading.Lock()
        self._recorded: set[str] = set()
        self._failure: BaseException | None = None

    def starting(self, conversation: str, source: CallSource, sent: Sequence[BaseMessage]) -> None:
        with self._lock:
            if self._failure is not None:
                raise _again(self._failure)
            if conversation == MAIN and source is CallSource.AGENT:
                for message in sent:
                    if not isinstance(message, AIMessage):
                        self._record(message)
            self._transcript.allowance.check()

    def finished(self, conversation: str, source: CallSource, received: AIMessage) -> None:
        with self._lock:
            if conversation == MAIN and source is CallSource.AGENT:
                self._record(received)
            else:
                self._transcript.count(received)

    def fail(self, error: BaseException) -> None:
        with self._lock:
            if self._failure is None:
                self._failure = error

    def _record(self, message: BaseMessage) -> None:
        key = message.id or f"{message.type}\0{message.text}"
        if key not in self._recorded:
            self._recorded.add(key)
            self._transcript.add(_role(message), message)


def _role(message: BaseMessage) -> str:
    match message:
        case SystemMessage():
            return "system"
        case AIMessage():
            return "assistant"
        case ToolMessage():
            return "tool"
        case _ if message.additional_kwargs.get("lc_source") == CallSource.SUMMARIZATION:
            return "summary"
        case _:
            return "muninn"


def _again(failure: BaseException) -> Exception:
    if isinstance(failure, UsageLimitError):
        return UsageLimitError(str(failure), failure.resets_at)
    if isinstance(failure, BudgetReachedError):
        return BudgetReachedError(str(failure))
    return SubagentFailedError(f"stopped because a sub-agent failed: {failure}")


class _Subagents:
    """Starts sub-agents for the main agent, no more than the node's limit at once."""

    def __init__(self, task: AuditTask, engine: AgentEngine, meter: _Meter) -> None:
        self._task = task
        self._engine = engine
        self._meter = meter
        self._folders = task.folders(output_writable=False)
        self._gate = threading.BoundedSemaphore(task.node.max_subagents)
        self._lock = threading.Lock()
        self.started = 0

    def spawn(self, role: Role, prompt: str, attachments: Sequence[Attachment] = ()) -> str:
        try:
            message = prompt + attached_text(self._folders, attachments)
        except (SandboxError, ValueError) as error:
            return f"error: no sub-agent started: {error}"
        except OSError as error:
            return f"error: no sub-agent started: an attachment cannot be read: {error.strerror}"
        with self._lock:
            self.started += 1
            name = f"sub-{self.started}"
        instructions = SUBAGENT_INSTRUCTIONS.format(
            role=role, work=ROLE_WORK[role], skill=self._task.skill_root
        )
        spec = AgentSpec(name, self._task.chat, instructions, read_tools(self._folders))
        with self._gate:
            conversation = self._engine.open(spec, self._meter)
            try:
                return conversation.send(message)
            except ModelCallError as error:
                first_line = (str(error).splitlines() or [""])[0]
                return f"error: the sub-agent failed: {first_line[:MAX_ERROR_CHARACTERS]}"
            except BaseException as error:
                self._meter.fail(error)
                raise

    def tool(self) -> BaseTool:
        return StructuredTool.from_function(
            func=self.spawn,
            name=SPAWN_TOOL,
            description="Start a sub-agent and wait for its reply. It starts with no other "
            "context than its prompt and attachments, and can only read the three folders.",
            args_schema=SpawnArguments,
        )


def _files(folder: Path) -> list[str]:
    return sorted(
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*")
        if path.is_file(follow_symlinks=False)
    )
