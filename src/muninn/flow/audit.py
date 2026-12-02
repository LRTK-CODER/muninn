import contextlib
import json
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from typing import Any, Self

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from muninn.core.audit import (
    ARCHITECTURE_FILE,
    MAX_SHOWN_ID_CHARACTERS,
    AuditCheck,
    OpenWork,
    is_agent_id,
)
from muninn.core.errors import (
    BudgetReachedError,
    ModelCallError,
    SpendCapReachedError,
    ToolUnavailableError,
    UsageLimitError,
)
from muninn.core.flow import AuditNode, ModelSpec
from muninn.core.ledger import REASSIGNABLE
from muninn.core.models import SubagentRole, SubagentRun, SubagentStatus
from muninn.core.pricing import Price
from muninn.core.results import (
    AuditOutput,
    CoverageCritic,
    HuntingLimit,
    OpenWorkRounds,
    plural,
)
from muninn.flow.audit_check import (
    MAX_READ_BYTES,
    METADATA_FILE,
    OutputState,
    check_audit_output,
    read_open_work,
    read_output_state,
    read_run_state,
    read_units_and_records,
)
from muninn.flow.audit_tools import OUTPUT, AuditScriptTools
from muninn.flow.audit_work import (
    HUNTING_BY_MUNINN,
    MAX_IDLE_WORK_ROUNDS,
    MAX_WORK_ROUNDS,
    last_work_message,
    not_closed_problem,
    without_fingerprints,
    work_message,
)
from muninn.flow.critic_gaps import CriticGaps
from muninn.flow.failed_calls import ModelDeclinedError
from muninn.flow.folders import (
    Attached,
    Attachment,
    Folders,
    Root,
    attached_text,
    read_tools,
    write_tools,
)
from muninn.flow.hunters import (
    HUNTER,
    LEDGER_LEFT_OUT,
    NO_UNITS_FOR_SPAWN,
    Hunters,
    refuse_units,
    unit_block,
)
from muninn.flow.hunting import (
    DECLINED_HUNTER,
    HuntingTime,
    declined_hunter_reason,
    hunting_notice,
    status_after_a_decline,
    status_after_the_critic,
    status_after_the_limit,
)
from muninn.flow.ledger_tools import KEPT_FILES, LEDGER_PATH, GivenUnit, LedgerTools
from muninn.flow.ports import (
    AgentConversation,
    AgentEngine,
    AgentSpec,
    CallSource,
    ChatModel,
    RetryNotice,
    SkillScripts,
)
from muninn.flow.replies import Replies, unfenced
from muninn.flow.together import Line
from muninn.flow.tools import SandboxError
from muninn.flow.transcript import Transcript
from muninn.flow.verifiers import VERIFY_CANDIDATES, ReplyCheck, Verifiers

MAIN = "main"
SPAWN_TOOL = "spawn_subagent"
SORT_TOOL = "sort_coverage_ledger"
MAX_ERROR_CHARACTERS = 500
MAX_CHECK_ROUNDS = 2
MAX_SEND_BACKS = 2
CRITIC_SECTION = "## Coverage-critic waves"
CRITIC_SOURCE = "HUNTING.md"
INCOMPLETE_REASON = "coverage_critic_not_clean"
STOP_REASONS: tuple[tuple[type[Exception], str], ...] = (
    (SpendCapReachedError, "spending_cap_reached"),
    (BudgetReachedError, "budget_reached"),
    (UsageLimitError, "usage_limit_reached"),
    (ModelCallError, "model_call_failed"),
)
STOPS = tuple(kind for kind, _ in STOP_REASONS)
_CLAIMS_TO_BE_JSON = re.compile(r"\s*(```(?i:json)?\s*)?\{")
MAX_UNREADABLE_CHARACTERS = 200

CRITIC_PROMPT = """\
You are the final-clean coverage critic of a security audit that muninn runs. The first \
attachment is the section "Coverage-critic waves" of the audit skill."""
CRITIC_PROMPT_END = """\
Read the source under /target to judge the coverage as the section says. You write nothing and \
run nothing. Reply with exactly the JSON that the section requires, and nothing else."""
CRITIC_FILES = (ARCHITECTURE_FILE, "coverage-ledger.json")

ROLE_WORK: Mapping[SubagentRole, str] = {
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

You have no shell. Your tools:
- list_files, read_file and grep read the three folders.
- write_file writes a whole file under /output, and edit_file replaces one exact text in a file \
under /output.
- spawn_subagent starts a sub-agent with a role, research or general, and a prompt. Attach files \
or line ranges to it, and muninn appends their text to the prompt unchanged. A line range that \
ends past the end of a file is cut at the last line, and a folder attaches the list of its \
entries; the result then starts with a line "muninn: ..." for each. A sub-agent starts with no \
other context, can only read the three folders, cannot write files or start sub-agents, \
and returns its result as text. The spawn_subagent calls of one reply run at the same time, at \
most {limit} at once. spawn_subagent takes an agent_id, the canonical lowercase agent ID the \
skill uses for the agent. Each agent_id works once, and the coverage ledger may only name an agent \
that you started with that agent_id.

The skill tells you to run two Node.js validators and to keep a sorted coverage ledger. You have \
no shell, so muninn runs them for you. validate_coverage_ledger runs \
`node {skill}/validate-coverage-ledger.cjs /output/coverage-ledger.json` and validate_findings \
runs `node {skill}/validate-findings.cjs /output/findings.json`; both return the exit code and \
output. coverage_id returns the coverage ID of a unit's canonical_refs by the skill's rule. \
sort_coverage_ledger puts the units of /output/coverage-ledger.json in the order the validator \
requires. No other code runs."""

REPLIES = "/replies"

_BEFORE_APPLY_REPLY = f"""

In this audit muninn keeps {OUTPUT}/coverage-ledger.json and {OUTPUT}/findings.json. \
write_file and edit_file refuse both. Read them with read_file or ledger_overview, and change \
them only with these tools. Each of them saves a change only when the skill's validator accepts \
it, and keeps the units and the records sorted. sort_coverage_ledger does not exist here.
- ledger_overview lists each unit on one line, with a handle such as u1, and each record.
- add_units adds units, or makes the ledger. You give canonical_refs, the human fields and \
starting_paths. muninn makes the coverage_id and fills the evidence fields empty.
- update_unit replaces fields of one unit. reassign_unit archives the evidence of a unit and \
plans it again in the next wave.
- put_record adds or replaces one record of findings.json. remove_record deletes one.
"""

_APPLY_REPLY_BY_AGENT = (
    "- apply_reply(agent_id) copies the last reply of a sub-agent into the two files by the "
    "skill's rules. A hunter's reply gives each unit it names its disposition, paths, checks, "
    "fingerprints and unresolved facts. A candidate verifier's reply is written as a record, and "
    "each unit that lists its fingerprint gets a source check owned by that verifier. A record "
    "verifier's replace puts its record in place of the one it checked. It returns a short "
    "summary, with the uncovered and hardening entries of a hunter in full, and refuses a reply "
    "it cannot apply with the reason.\n"
)

_APPLY_REPLY_BY_MUNINN = (
    "- apply_reply(agent_id) copies the last reply of a verifier into the two files by the "
    "skill's rules. A candidate verifier's reply is written as a record, and each unit that "
    "lists its fingerprint gets a source check owned by that verifier. A record verifier's "
    "replace puts its record in place of the one it checked. It returns a short summary and "
    "refuses a reply it cannot apply with the reason. It refuses a hunter's reply: a unit is "
    "hunted only through hunt_units.\n"
)

_AFTER_APPLY_REPLY = f"""A unit is named by its handle or its coverage_id.

verify_candidates and verify_records each start one verifier for every target with one call, \
run them together, and return one summary with a line for each. You give them the prompt and the \
attachments that all verifiers share, and muninn adds each target's own material. \
verify_candidates starts a general verifier, agent_id candidate-verifier-<n>, for each fingerprint \
that a unit lists with no record, or for the fingerprints you give; it applies a reply with the \
target's fingerprint like apply_reply, and not one with another fingerprint. verify_records \
starts a research verifier, agent_id record-verifier-<n>, for each needs_validation or confirmed \
record, or for the records you give; it applies nothing, so a replace is yours to decide. muninn \
decides no verdict. A reply that is not applied is kept at the path in the summary.

muninn keeps the last reply of each sub-agent that you started with an agent_id, in {REPLIES}, a \
fourth folder that only you can see, read-only. A reply that is one JSON value is \
{REPLIES}/<agent_id>.json, pretty-printed, and any other reply is {REPLIES}/<agent_id>.md. Read \
it with read_file, or attach it, or a range of its lines, to another sub-agent."""

BOOKKEEPING_HEAD = _BEFORE_APPLY_REPLY + _APPLY_REPLY_BY_AGENT + _AFTER_APPLY_REPLY

SPAWN_UNITS_NOTICE = """

spawn_subagent also takes units: handles or coverage_ids of planned units, with an agent_id. \
muninn marks them in_progress for that agent before it starts. When the sub-agent returns, \
muninn reads its reply as the hunter's reply for those units: it must name each of them once and \
no other. A \
reply that cannot be applied goes back to the sub-agent, twice at most, and then a unit that is \
still wrong goes back to planned. muninn applies the reply and gives you the summary and the \
path of the whole reply, not the reply itself. A sub-agent that fails puts its units back to \
planned. A sub-agent started without units gives you its whole reply, and you apply it with \
apply_reply."""

BOOKKEEPING_NOTICE = BOOKKEEPING_HEAD + SPAWN_UNITS_NOTICE

HUNT_UNITS_NOTICE = """

hunt_units starts one general hunter, agent_id hunter-<n>, for each unit that is planned, runs \
them together, and returns one summary with a part for each: the unit's handle, the hunter's \
agent_id and what muninn did with its reply. You give it the prompt and the attachments that all \
hunters share, and muninn adds each hunter's agent_id, its unit from the ledger and the shape of \
its reply. It takes no list of units: defer a unit with update_unit in an earlier reply when no \
hunter should start for it, and plan a unit again with reassign_unit to have the next call hunt \
it. Before the first hunter starts, muninn marks every planned unit in_progress for its hunter \
with one change of the ledger, and the hunters start in the order of the handles. From then until \
its hunter has returned, update_unit refuses to change a unit, so a call of update_unit in the \
same reply as hunt_units may be refused. When a hunter returns, muninn reads its reply as the \
hunter's reply for that unit: it must name the unit once and no other. A reply that cannot be \
applied goes back to the hunter, twice at most, and then a unit that is still wrong goes back to \
planned. muninn applies the reply and gives you the summary and the path of the whole reply, not \
the reply itself. A hunter that fails puts its unit back to planned. spawn_subagent takes no \
units, so a hunter starts only through hunt_units. A sub-agent that spawn_subagent starts gives \
you its whole reply. apply_reply applies it when it is a verifier's reply and refuses it when it \
is a hunter's."""


def bookkeeping_notice(hunters: str) -> str:
    """What the main agent is told about the tools of the ledger, and how a hunter starts. With
    `hunters` muninn, apply_reply is described as a verifier's tool, since it refuses a hunter's
    reply."""
    if hunters == "muninn":
        return _BEFORE_APPLY_REPLY + _APPLY_REPLY_BY_MUNINN + _AFTER_APPLY_REPLY + HUNT_UNITS_NOTICE
    return BOOKKEEPING_HEAD + SPAWN_UNITS_NOTICE


STOP_NOTICE = f"""

After you stop, muninn reads {OUTPUT}, whatever run_status you wrote. It sends back the work the \
output still shows as open: a missing architecture.md, a coverage ledger with no unit, a unit \
that is planned or in_progress, a fingerprint that a unit lists with no record in \
findings.json, and a REPORT.md that is missing or was written before the records last changed. \
When nothing is open, it runs the skill's final coverage critic itself and sends you its reply \
when it names missing work. A final critic that has not run yet is therefore no reason to end \
as incomplete."""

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


RUN_FACTS = """\
Run facts from muninn:
- The repository name is {repo}.
- The source ref is {source_ref}.
- /target is a snapshot of the source, not a Git repository: there is no commit, no dirty state \
and no remote."""


@dataclass(frozen=True, slots=True)
class SubagentModel:
    """The model the sub-agents of an audit node run on, and its price."""

    spec: str
    chat: ChatModel
    price: Price


@dataclass(frozen=True, slots=True)
class AuditTask:
    """One start of an audit node: the node, its models, the facts about the run it belongs to,
    and the host folders of its three roots."""

    node: AuditNode
    chat: ChatModel
    subagent_model: SubagentModel
    repo: str
    source_ref: str
    source: Path
    skill: Path
    output: Path
    handles: Path | None = None
    bookkeeping_dir: Path | None = None

    @property
    def skill_root(self) -> str:
        return f"/skills/{self.node.skill.name}"

    @property
    def first_message(self) -> str:
        facts = RUN_FACTS.format(repo=self.repo, source_ref=self.source_ref)
        return f"{self.node.task.rstrip()}\n\n{facts}"

    def folders(self, *, output_writable: bool, replies: Path | None = None) -> Folders:
        """The three folders of the audit, and with `replies` the read-only folder of the replies
        that muninn keeps."""
        kept = output_writable and self.node.bookkeeping == "muninn"
        roots = [
            Root("/target", self.source, writable=False),
            Root(self.skill_root, self.skill, writable=False),
            Root(OUTPUT, self.output, writable=output_writable),
        ]
        if replies is not None:
            roots.append(Root(REPLIES, replies, writable=False))
        return Folders(roots, KEPT_FILES if kept else None)


class AuditOutputRefusedError(Exception):
    """The output folder of a finished audit did not pass muninn's check."""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = list(problems)
        super().__init__(f"the audit output did not pass muninn's check:\n{_listed(problems)}")


def _listed(problems: Sequence[str]) -> str:
    return "\n".join(f"- {problem}" for problem in problems)


def _correction(problems: Sequence[str], round_number: int) -> str:
    return (
        "muninn checked the output folder after you stopped, and it did not pass:\n"
        f"{_listed(problems)}\n\n"
        f"Fix every problem in {OUTPUT}, then finish again. muninn checks again after you stop. "
        f"This is correction {round_number} of {MAX_CHECK_ROUNDS}; a result that still has "
        "problems after the last one fails the audit."
    )


class SubagentFailedError(Exception):
    pass


class SpawnArguments(BaseModel):
    role: SubagentRole = Field(
        description="research for focused source exploration and fact checks, general for broad "
        "investigation."
    )
    prompt: str = Field(description="Everything the sub-agent needs to know to do its task.")
    attachments: list[Attachment] = Field(
        default_factory=list,
        description="Files, or line ranges of files, under the three folders. muninn appends "
        "their text to the prompt unchanged. A line range that ends past the end of a file is cut "
        "at the last line. A folder attaches the list of its entries. muninn tells you each time "
        "in the reply.",
    )
    agent_id: str | None = Field(
        default=None,
        description="The canonical lowercase agent ID the skill gives this agent, such as "
        "hunter-1: 1 to 64 characters of a-z, 0-9, _ and -, starting with a letter or digit. "
        "Each agent_id can be used once in a run. The coverage ledger may only name an agent "
        "that was started with that agent_id.",
    )


class SpawnWithoutUnits(SpawnArguments):
    """The arguments of spawn_subagent when muninn starts the hunters. A call that gives units is
    refused, as the schema shown to the model has no such argument."""

    @model_validator(mode="before")
    @classmethod
    def _no_units(cls, data: Any) -> Any:
        return refuse_units(data, NO_UNITS_FOR_SPAWN)


class SpawnWithUnits(SpawnArguments):
    units: list[str] | None = Field(
        default=None,
        description="Handles (u1) or coverage_ids of planned units to give this sub-agent as its "
        "hunter. Needs agent_id. muninn marks them in_progress for that agent before it starts, "
        "applies the reply to them when it returns, and gives you a summary and the path of the "
        "whole reply. The reply must name each unit once and no other.",
    )


class _ReportWatch:
    """Whether REPORT.md is older than the records, from what the output folder showed at each
    stop of the main agent. `look` takes the state of the folder at a stop, before the output
    check runs, so it sees every stop, also one that the check sends back. Looking again at the
    same stop changes nothing.

    - A report that was written again since the last look is in line, even with the same bytes,
      and so is one written together with the records.
    - A report that was not written again while the records or the state of a unit changed is
      stale until it is written again.
    - The first look has nothing to compare with.
    - Once the gate has `hold`-ed a stale report, it stays stale for the rest of the audit: the
      write that muninn's own last message asks for does not close it.
    """

    def __init__(self, output: Path) -> None:
        self._output = output
        self._seen: OutputState | None = None
        self._stale = False
        self._held = False

    def look(self) -> None:
        state = read_output_state(self._output)
        if self._seen is not None and not self._held:
            if state.report != self._seen.report:
                self._stale = False
            elif state.records != self._seen.records:
                self._stale = True
        self._seen = state

    @property
    def stale(self) -> bool:
        """Whether the report is stale and still a regular file."""
        return self._stale and self._seen is not None and self._seen.report is not None

    def hold(self) -> None:
        """Keep a stale report stale from now on."""
        self._held = self._held or self.stale


def run_audit(  # noqa: PLR0913
    task: AuditTask,
    engine: AgentEngine,
    scripts: SkillScripts,
    transcript: Transcript,
    save_subagent: Callable[[SubagentRun], None],
    keep: Callable[[AuditOutput], None],
    clock: Callable[[], float] = time.monotonic,
) -> AuditOutput:
    """Run the main agent until it stops, then check the output folder it wrote.

    A check with problems goes back to the main conversation as a message, at most
    MAX_CHECK_ROUNDS times. The node fails when the last check still has problems, and at once,
    with no message, when a validator could not run.

    With rounds on the node, an audit that passes the check meets muninn's stop gate whatever
    run_status it wrote: see `_StopGate`. The gate sends the work the output folder still shows
    as open back to the main agent, and runs muninn's final coverage critic once nothing is open.
    In that mode the check leaves the open work to the gate, so a unit that is not finished, a
    fingerprint with no record and a missing architecture.md are not problems of the check.

    A model call that fails, a usage limit, the budget or the spending cap can stop the main
    conversation. When the check has no problem and there is something to keep (see
    `_kept_check`), muninn builds the result of an audit that ended as incomplete from what the
    output folder holds, hands it to `keep`, and raises the error that stopped the conversation, so
    the node and the run end as they do for every other error. An error of `keep` does not replace
    it. Otherwise nothing is kept and the error is raised as it is.

    `transcript` records the main conversation and holds the node's totals. Each sub-agent gets
    a transcript of its own, and `save_subagent` writes its record when it starts and ends.

    With `hunting_minutes` on the node, a `HuntingTime` on `clock` (seconds, from the start of this
    call) ends the hunt: see `HuntingTime`, `LedgerTools` and `_StopGate`.
    """
    meter = _Meter(transcript)
    replies = _replies(task)
    folders = task.folders(
        output_writable=True, replies=None if replies is None else replies.folder
    )
    minutes = task.node.hunting_minutes
    hunting = None if minutes is None else HuntingTime(minutes, clock)
    ledger = _ledger_tools(task, folders, scripts, replies, hunting)
    subagents = _Subagents(task, engine, meter, save_subagent, ledger, replies, hunting)
    instructions = MAIN_INSTRUCTIONS.format(skill=task.skill_root, limit=task.node.max_subagents)
    if ledger is not None:
        instructions += bookkeeping_notice(task.node.hunters)
    if hunting is not None:
        instructions += hunting_notice(hunting.minutes, hunters=task.node.hunters)
    watch = _ReportWatch(task.output) if task.node.critic_rounds > 0 else None
    if watch is not None:
        instructions += STOP_NOTICE
    gaps = None if watch is None or ledger is None else CriticGaps(ledger)
    tools = main_tools(folders, task.output, scripts, subagents.tool(), ledger)
    if gaps is not None:
        tools += gaps.tools()
    if ledger is not None and replies is not None:
        tools += Verifiers(task.output, replies, ledger, subagents, task.node.max_subagents).tools()
        if task.node.hunters == "muninn":
            hunters = Hunters(subagents, hunting)
            tools += hunters.tools()
    conversation = engine.open(AgentSpec(MAIN, task.chat, instructions, tools), meter)
    ended = _conversed(task, conversation, folders, scripts, subagents, watch, gaps)
    if ended.error is None:
        return _audit_output(ended, folders, task.output, subagents, hunting, ledger, transcript)
    with contextlib.suppress(Exception):
        keep(_audit_output(ended, folders, task.output, subagents, hunting, ledger, transcript))
    raise ended.error


def _audit_output(  # noqa: PLR0913
    ended: "_Ended",
    folders: Folders,
    output: Path,
    subagents: "_Subagents",
    hunting: HuntingTime | None,
    ledger: LedgerTools | None,
    transcript: Transcript,
) -> AuditOutput:
    check = ended.check
    if check.problems or check.run_status is None:
        raise AuditOutputRefusedError(check.problems)
    hunting_result = _hunting_result(hunting, ledger)
    run_status, incomplete_reason = status_after_the_limit(
        check.run_status, check.incomplete_reason, hunting_result
    )
    run_status, incomplete_reason = status_after_a_decline(
        run_status,
        incomplete_reason,
        0 if ledger is None else ledger.deferred_for_a_decline(),
        _unjudged_declined_candidates(output, ledger),
    )
    run_status, incomplete_reason = status_after_the_critic(
        run_status, incomplete_reason, INCOMPLETE_REASON, critic_unsent=ended.critic_unsent
    )
    if (run_status, incomplete_reason) != (check.run_status, check.incomplete_reason):
        _write_run_state(folders, run_status, incomplete_reason)
    return AuditOutput(
        run_status=run_status,
        incomplete_reason=incomplete_reason,
        records=check.records,
        subagents=subagents.started,
        ledger=check.ledger,
        findings=check.findings,
        files=_files(output),
        coverage_critic=ended.coverage,
        open_work=ended.open_work,
        hunting=hunting_result,
        model_retries=transcript.model_retries,
        stopped_by=None
        if ended.error is None
        else (str(ended.error).splitlines() or [""])[0][:MAX_ERROR_CHARACTERS],
    )


def _unjudged_declined_candidates(output: Path, ledger: LedgerTools | None) -> int:
    """How many fingerprints that a unit lists still have no record in the output folder now, and
    had their candidate verifier declined by the API."""
    if ledger is None:
        return 0
    declined = ledger.declined_verifiers(VERIFY_CANDIDATES)
    return sum(1 for found in read_open_work(output).fingerprints if found.fingerprint in declined)


@dataclass(frozen=True, slots=True)
class _Ended:
    """How the main conversation ended: the last check, what the critic said last, the work rounds,
    whether the critic's last reply named gaps that muninn did not send back and, for an audit that
    an error stopped and muninn will keep, that error."""

    check: AuditCheck
    coverage: CoverageCritic | None = None
    open_work: OpenWorkRounds | None = None
    critic_unsent: bool = False
    error: Exception | None = None


def _conversed(  # noqa: PLR0913
    task: AuditTask,
    conversation: AgentConversation,
    folders: Folders,
    scripts: SkillScripts,
    subagents: "_Subagents",
    watch: _ReportWatch | None,
    gaps: CriticGaps | None,
) -> _Ended:
    gate: _StopGate | None = None
    try:
        conversation.send(task.first_message)
        check = _settled(
            conversation, task.output, scripts, subagents.agent_ids, watch, subagents.main_stopped
        )
        if watch is None or check.problems or check.run_status is None:
            return _Ended(check)
        gate = _StopGate(task, subagents, conversation, scripts, watch, gaps)
        ended = gate.run(check)
        return _Ended(ended.check, ended.coverage, ended.open_work, ended.critic_unsent)
    except STOPS as error:
        kept = _kept_check(error, task.output, folders, scripts, subagents, watch)
        if kept is None:
            raise
        work = (
            None
            if watch is None
            else _work_rounds(
                read_open_work(task.output, stale_report=watch.stale),
                0 if gate is None else gate.work_rounds,
            )
        )
        return _Ended(kept, open_work=work, error=error)


def _stop_reason(error: Exception) -> str:
    return next(reason for kind, reason in STOP_REASONS if isinstance(error, kind))


def _kept_check(  # noqa: PLR0913
    error: Exception,
    output: Path,
    folders: Folders,
    scripts: SkillScripts,
    subagents: "_Subagents",
    watch: _ReportWatch | None,
) -> AuditCheck | None:
    """Check an audit whose main conversation `error` stopped, for the result to keep.

    The folder must hold work to keep: see `_holds_work`. Then the state in run-metadata.json is
    set to incomplete with the reason of the error, unless the file says incomplete with a reason
    already, and the output check runs once, as at any stop of the main agent. Its verdict is
    returned when it has no problem. The result is None, and nothing is kept, when a step cannot be
    done: the metadata cannot be read, the audit has nothing to keep, the state cannot be set, a
    validator could not run, or the check finds a problem. An audit with nothing to keep leaves the
    folder as it was. No error of these steps replaces `error`."""
    try:
        status, reason = read_run_state(output)
        if status is None or not _holds_work(output):
            return None
        if not (status == "incomplete" and reason is not None):
            _write_run_state(folders, "incomplete", _stop_reason(error))
        check = _checked(output, scripts, subagents.agent_ids, watch, subagents.main_stopped)
    except Exception:  # noqa: BLE001
        return None
    if check.problems or check.run_status is None:
        return None
    return check


def _holds_work(output: Path) -> bool:
    """Whether the output folder holds work to keep: a record, or a unit that a hunt ended. A unit
    that was deferred or set aside with no hunt is none, so the units the hunting time defers
    when the audit stops do not make an audit worth keeping."""
    units, records = read_units_and_records(output)
    return bool(records) or any(unit.get("status") in REASSIGNABLE for unit in units)


def _hunting_result(hunting: HuntingTime | None, ledger: LedgerTools | None) -> HuntingLimit | None:
    if hunting is None or ledger is None:
        return None
    return hunting.result(ledger.deferred_for_the_limit())


def _write_run_state(folders: Folders, status: str, reason: str | None) -> None:
    """Set run_status and incomplete_reason in run-metadata.json and change no other character.

    The text of the two values is replaced where it stands, so every other character the agent
    wrote stays, numbers and escapes included. A file with no incomplete_reason gets it straight
    after the value of run_status. When the new text is over what the output check reads, the audit
    is refused and the file stays as it is. The reason is one of muninn's own words, which needs no
    escape.
    """

    def set_state(text: str) -> str:
        spans = _value_spans(text)
        quoted = "null" if reason is None else f'"{reason}"'
        edits = [(*spans["run_status"], f'"{status}"')]
        if "incomplete_reason" in spans:
            edits.append((*spans["incomplete_reason"], quoted))
        else:
            end = spans["run_status"][1]
            edits.append((end, end, f', "incomplete_reason": {quoted}'))
        for start, end, new in sorted(edits, reverse=True):
            text = text[:start] + new + text[end:]
        if len(text.encode("utf-8")) > MAX_READ_BYTES:
            raise AuditOutputRefusedError(
                [
                    f"{METADATA_FILE} cannot hold run_status {status} and its reason within "
                    f"{MAX_READ_BYTES} bytes. Make the file smaller."
                ]
            )
        return text

    folders.rewrite_file(f"{OUTPUT}/{METADATA_FILE}", set_state)


def _value_spans(text: str) -> dict[str, tuple[int, int]]:
    """Where the value of each member of the top-level JSON object in `text` starts and ends."""
    decoder = json.JSONDecoder()

    def skip(at: int) -> int:
        while text[at] in " \t\n\r":
            at += 1
        return at

    spans: dict[str, tuple[int, int]] = {}
    at = skip(skip(0) + 1)
    while text[at] != "}":
        key, at = decoder.raw_decode(text, at)
        start = skip(skip(at) + 1)
        _, at = decoder.raw_decode(text, start)
        spans[key] = (start, at)
        at = skip(at)
        if text[at] == ",":
            at = skip(at + 1)
    return spans


def main_tools(
    folders: Folders,
    output: Path,
    scripts: SkillScripts,
    spawn: BaseTool,
    ledger: LedgerTools | None,
) -> list[BaseTool]:
    """The tools of the main agent. With `ledger`, muninn keeps the ledger and the records: the
    agent has no sort_coverage_ledger, and gets the tools that change them."""
    script_tools = AuditScriptTools(folders, output, scripts).tools()
    if ledger is None:
        return [*read_tools(folders), *write_tools(folders), *script_tools, spawn]
    return [
        *read_tools(folders),
        *write_tools(folders),
        *(tool for tool in script_tools if tool.name != SORT_TOOL),
        *ledger.tools(),
        spawn,
    ]


def _replies(task: AuditTask) -> Replies | None:
    if task.node.bookkeeping == "agent":
        return None
    if task.bookkeeping_dir is None:
        raise ValueError("an audit whose ledger muninn keeps needs a folder for its replies")
    replies = Replies(task.bookkeeping_dir)
    replies.start()
    return replies


def _ledger_tools(
    task: AuditTask,
    folders: Folders,
    scripts: SkillScripts,
    replies: Replies | None,
    hunting: HuntingTime | None,
) -> LedgerTools | None:
    if replies is None:
        return None
    if task.handles is None:
        raise ValueError("an audit whose ledger muninn keeps needs a file for its handles")
    tools = LedgerTools(
        folders,
        task.output,
        scripts,
        task.handles,
        replies,
        hunting,
        hunters_by_muninn=task.node.hunters == "muninn",
    )
    tools.start()
    return tools


def _settled(  # noqa: PLR0913
    conversation: AgentConversation,
    output: Path,
    scripts: SkillScripts,
    started: Callable[[], frozenset[str]],
    watch: _ReportWatch | None,
    at_stop: Callable[[], bool],
) -> AuditCheck:
    check = _checked(output, scripts, started, watch, at_stop)
    for round_number in range(1, MAX_CHECK_ROUNDS + 1):
        if not check.problems:
            break
        conversation.send(_correction(check.problems, round_number))
        check = _checked(output, scripts, started, watch, at_stop)
    return check


def _checked(
    output: Path,
    scripts: SkillScripts,
    started: Callable[[], frozenset[str]],
    watch: _ReportWatch | None,
    at_stop: Callable[[], bool],
) -> AuditCheck:
    """The output check. The ledger may only name agents that `started` holds when the check runs.
    With a `watch`, the audit is gated: the watch looks at the folder first, at every stop, and
    the open work of the output is not a problem here, because the stop gate reads it. `at_stop`
    runs after the first look, because nothing runs while the agent is stopped, and when it changed
    the ledger the watch looks again: a report that was written before it is stale."""
    if watch is not None:
        watch.look()
    if at_stop() and watch is not None:
        watch.look()
    check = check_audit_output(
        output, scripts, started(), open_work_is_not_a_problem=watch is not None
    )
    for run in (check.ledger, check.findings):
        if run is not None and run.did_not_run:
            raise ToolUnavailableError(run.output.strip())
    return check


class _Meter:
    """The node's ModelCalls. It records each conversation in its own transcript, in order. A tool
    reply is recorded when its tool call ends. Before every call it records the messages the call
    sends that are not recorded yet, each once, then refuses the call if a sub-agent has failed or
    the allowance is spent. Every reply is recorded and counted when its
    call finishes, whatever its id. A summarizer's reply is counted in the conversation it
    shortens.

    Sub-agents call it from their own threads, so one lock guards all of it, the progress events
    the transcripts emit included. Once a sub-agent has failed, it refuses every later call of the
    node.
    """

    def __init__(self, transcript: Transcript) -> None:
        self._conversations = {MAIN: transcript}
        self._lock = threading.Lock()
        self._recorded: set[tuple[str, str]] = set()
        self._from_muninn: set[tuple[str, str]] = set()
        self._failure: BaseException | None = None

    def open_subagent(self, name: str, number: int, model: SubagentModel) -> Transcript:
        with self._lock:
            transcript = self._conversations[MAIN].subagent(
                number,
                model.price,
                model.chat.usage,
                ModelSpec.parse(model.spec).provider,
                model.chat.billing,
            )
            self._conversations[name] = transcript
            return transcript

    def starting(self, conversation: str, source: CallSource, sent: Sequence[BaseMessage]) -> None:
        with self._lock:
            transcript = self._conversations[conversation]
            if source is CallSource.AGENT:
                for message in sent:
                    if not isinstance(message, AIMessage):
                        self._record(conversation, message)
            if self._failure is not None:
                raise _again(self._failure)
            transcript.allowance.check()

    def finished(self, conversation: str, source: CallSource, received: AIMessage) -> None:
        with self._lock:
            transcript = self._conversations[conversation]
            if source is CallSource.AGENT:
                transcript.add(_role(received, conversation), received)
            else:
                transcript.count(received)

    def declined(self, conversation: str, source: CallSource, error: ModelDeclinedError) -> None:
        with self._lock:
            self._conversations[conversation].declined(error, source)

    def retrying(self, conversation: str, notice: RetryNotice) -> None:
        what = "summarizer call" if notice.source is CallSource.SUMMARIZATION else "model call"
        reason = (str(notice.error).splitlines() or [""])[0][:MAX_ERROR_CHARACTERS]
        with self._lock:
            self._conversations[conversation].retried(
                f"{what} failed: {reason}. Trying again in {notice.wait:.0f} s "
                f"(retry {notice.attempt} of {notice.attempts}).",
                cost_unknown=notice.cost_unknown,
            )

    def sent_back(self, conversation: str, message: str) -> None:
        """Count a message muninn is about to send to the agent of `conversation`, and record it
        as muninn's, not the main agent's."""
        with self._lock:
            self._from_muninn.add((conversation, message))
            self._conversations[conversation].sent_back()

    def cost_unknown(self, conversation: str) -> None:
        with self._lock:
            self._conversations[conversation].forget_cost()

    def replied(self, conversation: str, reply: ToolMessage) -> None:
        with self._lock:
            self._record(conversation, reply)

    def fail(self, error: BaseException) -> None:
        with self._lock:
            if self._failure is None:
                self._failure = error

    def _record(self, conversation: str, message: BaseMessage) -> None:
        key = (conversation, message.id or f"{message.type}\0{message.text}")
        if key not in self._recorded:
            self._recorded.add(key)
            role = (
                "muninn"
                if isinstance(message, HumanMessage)
                and (conversation, message.text) in self._from_muninn
                else _role(message, conversation)
            )
            self._conversations[conversation].add(role, message)


def _role(message: BaseMessage, conversation: str) -> str:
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
            return "muninn" if conversation == MAIN else MAIN


def _again(failure: BaseException) -> Exception:
    if isinstance(failure, UsageLimitError):
        return UsageLimitError(str(failure), failure.resets_at)
    if isinstance(failure, SpendCapReachedError):
        return SpendCapReachedError(str(failure))
    if isinstance(failure, BudgetReachedError):
        return BudgetReachedError(str(failure))
    return SubagentFailedError(f"stopped because a sub-agent failed: {failure}")


@dataclass(frozen=True, slots=True)
class _Spawned:
    text: str
    failed: bool
    refused: bool = False
    declined: ModelDeclinedError | None = None

    @property
    def was_declined(self) -> bool:
        return self.declined is not None


@dataclass(frozen=True, slots=True)
class _Given:
    """The units a hunter was given: the agent that owns them and their coverage IDs."""

    agent_id: str
    coverage_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Start:
    """A sub-agent that has its number and is ready to run."""

    role: SubagentRole
    message: str
    notes: tuple[str, ...]
    number: int
    agent_id: str | None
    given: _Given | None
    check: ReplyCheck | None = None
    note_hunting: bool = True
    defer_declined: bool = False


@dataclass(frozen=True, slots=True)
class _Problem:
    """Why a reply cannot be taken as it is, and the message that asks the sub-agent for another."""

    reason: str
    request: str


class _Subagents:
    """Starts sub-agents for the main agent, no more than the node's limit at once.

    With a `ledger`, a sub-agent can be given units: they are claimed before it starts, its reply
    is checked against them, and the reply is applied when it ends. With `replies`, the last reply
    of each sub-agent that has an agent ID is kept."""

    def __init__(  # noqa: PLR0913
        self,
        task: AuditTask,
        engine: AgentEngine,
        meter: _Meter,
        save: Callable[[SubagentRun], None],
        ledger: LedgerTools | None = None,
        replies: Replies | None = None,
        hunting: HuntingTime | None = None,
    ) -> None:
        self._task = task
        self._engine = engine
        self._meter = meter
        self._save = save
        self._ledger = ledger
        self._replies = replies
        self._hunting = hunting
        self._folders = task.folders(output_writable=False)
        self._read_tools = read_tools(self._folders)
        self._attachable = task.folders(
            output_writable=False, replies=None if replies is None else replies.folder
        )
        self._gate = threading.BoundedSemaphore(task.node.max_subagents)
        self._lock = threading.Lock()
        self._numbers: dict[str, int] = {}
        self._held: set[str] = set()
        self.started = 0

    def agent_ids(self) -> frozenset[str]:
        """The agent IDs of the sub-agents started so far, those that failed included."""
        with self._lock:
            return frozenset(self._numbers)

    def pick_ids(self, prefix: str, number: int) -> list[str]:
        """The next free `<prefix>-<n>` agent IDs, for sub-agents that a tool of muninn starts. Each
        is held, and refused to spawn_subagent, for good: it counts as used when its sub-agent
        starts, and stays held when its sub-agent never starts."""
        with self._lock:
            return self._pick(prefix, number)

    def _pick(self, prefix: str, number: int) -> list[str]:
        taken = self._numbers.keys() | self._held
        free = (name for n in count(1) if (name := f"{prefix}-{n}") not in taken)
        ids = [next(free) for _ in range(number)]
        self._held.update(ids)
        return ids

    def reply_path(self, agent_id: str) -> str | None:
        """The path the main agent reads the kept reply of the sub-agent at, or None."""
        return None if self._replies is None else self._replies.path_of(agent_id)

    def hunting_over(self) -> bool:
        return self._hunting is not None and self._hunting.over()

    def declined_candidates(self) -> frozenset[str]:
        """The fingerprints whose candidate verifier the API declined."""
        if self._ledger is None:
            return frozenset()
        return self._ledger.declined_verifiers(VERIFY_CANDIDATES)

    def main_stopped(self) -> bool:
        """The main agent has stopped and nothing runs: after the hunting time, defer every unit
        that is not finished, a unit in progress included. True when that changed the ledger."""
        return self._ledger is not None and self._ledger.defer_after_limit(running=True) > 0

    def spawn(
        self,
        role: SubagentRole,
        prompt: str,
        attachments: Sequence[Attachment] = (),
        agent_id: str | None = None,
    ) -> str:
        return self.run(role, prompt, attachments, agent_id).text

    def spawn_for_units(
        self,
        role: SubagentRole,
        prompt: str,
        attachments: Sequence[Attachment] = (),
        agent_id: str | None = None,
        units: Sequence[str] | None = None,
    ) -> str:
        return self.run(role, prompt, attachments, agent_id, units).text

    def run(  # noqa: PLR0913
        self,
        role: SubagentRole,
        prompt: str,
        attachments: Sequence[Attachment] = (),
        agent_id: str | None = None,
        units: Sequence[str] | None = None,
        *,
        check: ReplyCheck | None = None,
        picked: bool = False,
    ) -> _Spawned:
        """Start a sub-agent. `text` is what the main agent's tool call gets back, and `failed`
        says that this text reports a sub-agent that did not start or did not finish.

        A sub-agent started with an `agent_id` holds that ID for the rest of the run. With `units`,
        they become in_progress for that agent before it starts, and `text` is the summary of what
        its reply did to them. With a `check`, its reply must be one JSON value from the first
        reply, as for a sub-agent that was given units, and the reply is sent back with the
        reason and the shape of the check while the check finds it wrong. A sub-agent that was
        given units gets the line about the hunting time at the end of its text. An `agent_id`
        that muninn picked for a sub-agent of one of its tools is refused unless the call is that
        tool's start of it, which says so with `picked`."""
        if units and (self._ledger is None or agent_id is None):
            return _Spawned(
                "error: no sub-agent started: units need an agent_id, and an audit whose ledger "
                "muninn keeps",
                failed=True,
            )
        if units and (late := self.refused_for_time()) is not None:
            return late
        if agent_id is not None and not is_agent_id(agent_id):
            return _Spawned(
                f"error: no sub-agent started: agent_id {_shown(agent_id)} is not a canonical "
                f"lowercase agent ID; use 1 to 64 characters of a-z, 0-9, _ and -, starting with "
                "a letter or digit, and not con, prn, aux, nul, com1 to com9 or lpt1 to lpt9",
                failed=True,
            )
        try:
            attached = self._attached(attachments, for_units=bool(units))
        except (SandboxError, ValueError) as error:
            return _Spawned(f"error: no sub-agent started: {error}", failed=True)
        except OSError as error:
            return _Spawned(
                f"error: no sub-agent started: an attachment cannot be read: {error.strerror}",
                failed=True,
            )
        with self._lock:
            if agent_id is not None and (taken := self._taken(agent_id, picked=picked)) is not None:
                return taken
            given = None
            message = prompt + attached.text
            if units and self._ledger is not None and agent_id is not None:
                try:
                    claimed = self._ledger.claim(units, agent_id)
                except ValueError as error:
                    return _Spawned(f"error: no sub-agent started: {error}", failed=True)
                given = _Given(agent_id, tuple(unit.coverage_id for unit in claimed))
                message += "".join(f"\n\n{unit_block(unit)}" for unit in claimed)
            self.started += 1
            number = self.started
            if agent_id is not None:
                self._numbers[agent_id] = number
                self._held.discard(agent_id)
        return self._work(
            _Start(
                role,
                message,
                attached.notes,
                number,
                agent_id,
                given,
                check,
            )
        )

    def _taken(self, agent_id: str, *, picked: bool) -> _Spawned | None:
        """The refusal of an agent_id that a sub-agent used already, or that muninn picked for a
        sub-agent of its own that has not started, unless the call is the start of that one. The
        caller holds the lock."""
        if agent_id in self._numbers:
            return _Spawned(
                f"error: no sub-agent started: agent_id {agent_id} was already used by "
                f"sub-agent {self._numbers[agent_id]} of this run; each agent_id works once",
                failed=True,
            )
        if agent_id in self._held and not picked:
            return _Spawned(
                f"error: no sub-agent started: agent_id {agent_id} is taken: muninn picked it "
                "for a sub-agent that one of its tools starts; each agent_id works once",
                failed=True,
            )
        return None

    def _work(self, start: _Start) -> _Spawned:
        model = self._task.subagent_model
        with self._gate:
            if start.agent_id is not None and self._hunting is not None:
                self._hunting.note_start(start.agent_id)
            if start.given is not None and self._hunting is not None and self._hunting.over():
                return self._not_started(start, model, self._hunting)
            return self._conduct(start)

    def _conduct(self, start: _Start) -> _Spawned:
        """Run the sub-agent that has its number and its slot, and make its record."""
        role, number, agent_id, given = start.role, start.number, start.agent_id, start.given
        name = f"sub-{number}"
        model = self._task.subagent_model
        instructions = SUBAGENT_INSTRUCTIONS.format(
            role=role, work=ROLE_WORK[role], skill=self._task.skill_root
        )
        spec = AgentSpec(name, model.chat, instructions, self._read_tools)
        transcript = self._meter.open_subagent(name, number, model)
        record = SubagentRun(
            number=number,
            role=role,
            model=model.spec,
            billing=model.chat.billing,
            status=SubagentStatus.RUNNING,
            started_at=datetime.now(UTC),
            agent_id=agent_id,
        )
        self._save(record)

        def end(status: SubagentStatus, error: str | None = None) -> None:
            self._save(_ended(record, transcript, status, error))

        try:
            reply, problem, unfixed = self._converse(spec, start.message, given, check=start.check)
        except ModelCallError as error:
            end(SubagentStatus.FAILED, str(error))
            first_line = (str(error).splitlines() or [""])[0]
            shown_line = first_line[:MAX_ERROR_CHARACTERS]
            declined = error if isinstance(error, ModelDeclinedError) else None
            if declined is not None and start.defer_declined:
                failure = self._deferred_for_a_decline(given, shown_line)
            else:
                failure = f"error: the sub-agent failed: {shown_line}" + self._released(given)
            return _Spawned(failure + self._hunting_note(start), failed=True, declined=declined)
        except BaseException as error:
            end(SubagentStatus.FAILED, str(error) or type(error).__name__)
            self._meter.fail(error)
            with contextlib.suppress(Exception):
                self._released(given)
            raise
        end(SubagentStatus.DONE, unfixed)
        if self._replies is not None and agent_id is not None:
            self._replies.keep(agent_id, reply)
        if given is not None and self._ledger is not None:
            summary = self._ledger.settle(reply, given.agent_id, given.coverage_ids)
            summary += self._hunting_note(start)
            return _Spawned(_noted(start.notes, None, summary), failed=False)
        return _Spawned(_noted(start.notes, problem, reply), failed=False)

    def refused_for_time(self) -> _Spawned | None:
        """The refusal of a hunter after the hunting time, which also defers the planned units, or
        None while the time is open."""
        if self._hunting is None or not self._hunting.over():
            return None
        return self._refusal(self._hunting)

    def _refusal(self, hunting: HuntingTime) -> _Spawned:
        if self._ledger is not None:
            self._ledger.defer_after_limit()
        hunting.refuse_hunter()
        return _Spawned(hunting.refusal(), failed=True, refused=True)

    def _not_started(self, start: _Start, model: SubagentModel, hunting: HuntingTime) -> _Spawned:
        """A hunter whose hunting time ended while it waited for a slot: its record is saved as
        failed with no usage, and its units are released and deferred."""
        now = datetime.now(UTC)
        self._save(
            SubagentRun(
                number=start.number,
                role=start.role,
                model=model.spec,
                billing=model.chat.billing,
                status=SubagentStatus.FAILED,
                started_at=now,
                finished_at=now,
                error="the sub-agent did not start: the hunting time ended while it waited "
                "for a slot",
                agent_id=start.agent_id,
            )
        )
        self._released(start.given)
        return self._refusal(hunting)

    def _hunting_note(self, start: _Start) -> str:
        if start.given is None or self._hunting is None or not start.note_hunting:
            return ""
        return f"\n{self._hunting.line()}"

    def _released(self, given: _Given | None) -> str:
        if given is None or self._ledger is None:
            return ""
        handles = self._ledger.release(given.coverage_ids, given.agent_id)
        return f"; {', '.join(handles)} planned again with no owner" if handles else ""

    def _deferred_for_a_decline(self, given: _Given | None, explanation: str) -> str:
        """The failure line of a declined hunter whose units are deferred. The reason has the
        provider's explanation when the ledger takes it, and the fixed words alone when it
        refuses."""
        reason = declined_hunter_reason(explanation)
        if given is None or self._ledger is None:
            return f"error: {reason}"
        try:
            handles = self._ledger.defer_declined(given.coverage_ids, given.agent_id, reason)
        except ValueError:
            if reason == DECLINED_HUNTER:
                raise
            reason = DECLINED_HUNTER
            handles = self._ledger.defer_declined(given.coverage_ids, given.agent_id, reason)
        line = f"error: {reason}"
        if handles:
            line += (
                f"; {', '.join(handles)} deferred, since a new hunter would be sent the same task"
            )
        return line

    def _converse(
        self,
        spec: AgentSpec,
        message: str,
        given: _Given | None = None,
        *,
        check: ReplyCheck | None = None,
    ) -> tuple[str, str | None, str | None]:
        """The sub-agent's final reply, why it is not JSON when it begins like JSON and the agent
        did not fix it in MAX_SEND_BACKS send-backs, and the error of a send-back call that
        failed. Then the reply is the last one the sub-agent gave. A send-back call that the API
        declined raises ModelDeclinedError instead. Once muninn has sent a reply
        back, every reply must be one JSON value, whatever it begins with.

        For a sub-agent that was given units, the reply must be one JSON value from the start,
        and it must also fit the units: the same send-backs and the same count ask for a
        correction of what does not. A sub-agent with a `check` must give one JSON value from
        the start too, and a reply that the check finds wrong goes back in the same send-backs.
        A reply of any sub-agent that is one code fence around one JSON value is read as the text
        inside it, and that text is the reply from then on."""
        conversation = self._engine.open(spec, self._meter)
        reply = unfenced(conversation.send(message))
        problem = self._problem(reply, given, first=True, check=check)
        for _ in range(MAX_SEND_BACKS):
            if problem is None:
                break
            self._meter.sent_back(spec.name, problem.request)
            try:
                reply_again = conversation.send(problem.request)
            except ModelDeclinedError:
                raise
            except ModelCallError as error:
                return reply, problem.reason, str(error)
            reply = unfenced(reply_again)
            problem = self._problem(reply, given, first=False, check=check)
        return reply, None if problem is None else problem.reason, None

    def _problem(
        self, reply: str, given: _Given | None, *, first: bool, check: ReplyCheck | None
    ) -> _Problem | None:
        reason = _not_json(reply, strict=check is not None or given is not None or not first)
        if reason is not None:
            return _Problem(reason, _send_back(reason))
        if check is not None and (reason := check.misfit(reply)) is not None:
            return _Problem(reason, _shape_send_back(reason, check.shape))
        if given is None or self._ledger is None:
            return None
        problems = self._ledger.hunter_problems(reply, given.agent_id, given.coverage_ids)
        return _Problem("; ".join(problems), _units_send_back(problems)) if problems else None

    def give_units(self) -> list[GivenUnit]:
        """The first step of a call of hunt_units: every planned unit is given to a hunter with one
        change of the ledger, each with a new agent ID that is held until its hunter starts. The
        list is empty when no unit is planned."""
        ledger = self._kept()
        picked: list[str] = []

        def pick(number: int) -> list[str]:
            ids = self._pick(HUNTER, number)
            picked.extend(ids)
            return ids

        with self._lock:
            try:
                return ledger.give_planned(pick)
            except BaseException:
                self._held.difference_update(picked)
                raise

    def run_hunters(
        self, given: Sequence[GivenUnit], message: Callable[[GivenUnit], str]
    ) -> list[_Spawned]:
        """The second step: start the hunters of the units that `give_units` gave, in the order of
        the units, no more than the limit of the node at once.

        A worker takes a slot of the node, and with it the next hunter of the line, and gives that
        hunter its number before another worker can take the next one. The hunting time is read
        when the hunter is taken: when it is over, that hunter and every one after it do not
        start and get no message. Their units are deferred with one change of the ledger at that
        moment, while other hunters may still run, and each gets the refusal when all have ended.
        An error that is not a failed model call lets the other hunters go on and is raised when all
        have ended, the first one that happened."""
        ledger = self._kept()
        hunting = self._hunting
        errors: list[BaseException] = []
        line = Line(
            given,
            lambda: hunting is None or not hunting.over(),
            lambda never: self._defer_unstarted(never, errors),
        )
        taking = threading.Lock()
        results: dict[int, _Spawned] = {}
        lock = threading.Lock()

        def work() -> None:
            while True:
                with self._gate:
                    with taking:
                        taken = line.take()
                        if taken is None:
                            return
                        index, item = taken
                        number = self._numbered(item.agent_id)
                    try:
                        spawned = self._conduct(self._started(item, number, message(item)))
                    except BaseException as error:  # noqa: BLE001
                        with lock:
                            errors.append(error)
                    else:
                        with lock:
                            results[index] = spawned
                    finally:
                        ledger.returned([item.agent_id])

        workers = max(1, min(self._task.node.max_subagents, len(given)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for _ in range(workers):
                pool.submit(work)
        never = line.never_taken()
        if never and hunting is not None:
            refused = _Spawned(hunting.refusal(), failed=True, refused=True)
            results.update({index: refused for index, _ in never})
        if errors:
            raise errors[0]
        return [results[index] for index in range(len(given))]

    def _defer_unstarted(
        self, never: Sequence[tuple[int, GivenUnit]], errors: list[BaseException]
    ) -> None:
        """Defer the units of the hunters that will not start, and count each hunter as refused.
        An error is added to `errors`, so the hunters that run go on."""
        hunting = self._hunting
        if hunting is None:
            return
        try:
            owners = {item.unit.coverage_id: item.agent_id for _, item in never}
            ledger = self._kept()
            ledger.defer_unstarted(owners)
            ledger.returned(owners.values())
        except BaseException as error:  # noqa: BLE001
            errors.append(error)
            return
        for _ in never:
            hunting.refuse_hunter()

    def _kept(self) -> LedgerTools:
        if self._ledger is None:
            raise ValueError("hunters need an audit whose ledger muninn keeps")
        return self._ledger

    def _numbered(self, agent_id: str) -> int:
        """The number of a hunter that has been taken from the line. Its agent ID moves from the
        IDs held to the IDs of the sub-agents that started."""
        with self._lock:
            self.started += 1
            self._numbers[agent_id] = self.started
            self._held.discard(agent_id)
            return self.started

    @staticmethod
    def _started(item: GivenUnit, number: int, message: str) -> _Start:
        given = _Given(item.agent_id, (item.unit.coverage_id,))
        return _Start(
            "general",
            message,
            (),
            number,
            item.agent_id,
            given,
            note_hunting=False,
            defer_declined=True,
        )

    def attach(self, attachments: Sequence[Attachment], *, for_units: bool = False) -> Attached:
        """The text of the attachments, for a call that starts several sub-agents with one prompt.
        With `for_units`, the coverage ledger is left out and a note says so. Raises ValueError,
        which the tool reports, for an attachment muninn cannot attach."""
        try:
            return self._attached(attachments, for_units=for_units)
        except (SandboxError, ValueError) as error:
            raise ValueError(f"no sub-agent started: {error}") from error
        except OSError as error:
            raise ValueError(
                f"no sub-agent started: an attachment cannot be read: {error.strerror}"
            ) from error

    def _attached(self, attachments: Sequence[Attachment], *, for_units: bool) -> Attached:
        """The text of the attachments. A sub-agent that is given units is not sent the coverage
        ledger, because muninn adds its units to its message: the ledger is left out, with a note
        in the text for the main agent."""
        kept = [
            attachment
            for attachment in attachments
            if not for_units or not self._attachable.names_same_file(attachment.path, LEDGER_PATH)
        ]
        attached = attached_text(self._attachable, kept)
        if len(kept) == len(attachments):
            return attached
        return Attached(attached.text, (LEDGER_LEFT_OUT, *attached.notes))

    def start_verifier(
        self, role: SubagentRole, message: str, agent_id: str, check: ReplyCheck
    ) -> _Spawned:
        """Start a verifier: a sub-agent with an agent ID whose reply is one JSON value that
        `check` finds fit, or is sent back."""
        return self.run(role, message, (), agent_id, check=check, picked=True)

    def tool(self) -> BaseTool:
        description = (
            "Start a sub-agent and wait for its reply. It starts with no other "
            "context than its prompt and attachments, and can only read the three folders."
        )
        if self._ledger is None or self._task.node.hunters == "muninn":
            return StructuredTool.from_function(
                func=self.spawn,
                name=SPAWN_TOOL,
                description=description,
                args_schema=SpawnWithoutUnits if self._ledger is not None else SpawnArguments,
            )
        return StructuredTool.from_function(
            func=self.spawn_for_units,
            name=SPAWN_TOOL,
            description=f"{description} With units, it is the hunter of those planned units, and "
            "muninn applies its reply to them.",
            args_schema=SpawnWithUnits,
        )


def _noted(notes: Sequence[str], problem: str | None, reply: str) -> str:
    """The reply the main agent gets: the reply, after a `muninn:` line for each note of the
    attachments and one more when the reply is not JSON although it begins like JSON."""
    lines = list(notes)
    if problem is not None:
        lines.append(
            f"the reply below is not valid JSON: {problem}. muninn asked the sub-agent to "
            "correct it and did not get valid JSON."
        )
    if not lines:
        return reply
    return "".join(f"muninn: {line}\n" for line in lines) + f"\n{reply}"


def _constant(constant: str) -> object:
    raise ValueError(f"{constant} is not a JSON value")


def _not_json(reply: str, *, strict: bool) -> str | None:
    """Why a reply is not one JSON value, or None when it is. Unless `strict`, only a reply that
    begins with a brace, bare or inside an untagged or json code fence, is checked: prose can
    begin with a bracket or with a quoted code block, so neither makes a reply a claim to be
    JSON."""
    if not strict and not _CLAIMS_TO_BE_JSON.match(reply):
        return None
    try:
        json.loads(reply, parse_constant=_constant)
    except (ValueError, RecursionError) as error:
        return str(error)
    return None


def _send_back(problem: str) -> str:
    return (
        f"muninn checked your reply: it is not valid JSON ({problem}). Your reply must be exactly "
        "one JSON value and nothing else, with no code fence and no text around it. Reply again "
        "with the corrected JSON only."
    )


def _shape_send_back(reason: str, shape: str) -> str:
    return (
        f"muninn checked your reply, and it cannot be used: {reason}\n\n"
        f"The shape of your reply:\n{shape}\n\n"
        "Reply again with exactly one JSON object of this shape and nothing else."
    )


def _units_send_back(problems: Sequence[str]) -> str:
    listed = "\n".join(f"- {problem}" for problem in problems)
    return (
        "muninn checked your reply against the units you were given, and it cannot be applied:\n"
        f"{listed}\n"
        "Reply again with exactly one JSON object and nothing else, with one entry in units for "
        "each unit you were given and no entry for any other."
    )


def _shown(text: str) -> str:
    return repr(text[:MAX_SHOWN_ID_CHARACTERS])


def _ended(
    record: SubagentRun, transcript: Transcript, status: SubagentStatus, error: str | None
) -> SubagentRun:
    return replace(
        record,
        status=status,
        finished_at=datetime.now(UTC),
        input_tokens=transcript.input_tokens,
        output_tokens=transcript.output_tokens,
        cached_input_tokens=transcript.cached_input_tokens,
        cost_usd=transcript.cost_usd,
        model_calls=transcript.model_calls,
        model_retries=transcript.model_retries,
        send_backs=transcript.send_backs,
        tool_calls=transcript.tool_calls,
        error=error,
    )


def _files(folder: Path) -> list[str]:
    return sorted(
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*")
        if path.is_file(follow_symlinks=False)
    )


class _CriticAnswer(BaseModel):
    """The part of the critic's JSON that muninn reads. Other keys are ignored."""

    model_config = ConfigDict(extra="ignore")

    missing_units: list[dict[str, Any]]
    reassign_ids: list[str] | None = None

    @model_validator(mode="after")
    def _a_clean_verdict_names_both_lists(self) -> Self:
        if self.reassign_ids is None and not self.missing_units:
            raise ValueError("a verdict with no missing units must also give reassign_ids")
        return self


@dataclass(frozen=True, slots=True)
class _CriticReply:
    """The critic's answer and its JSON text, and the places, from 0, of the missing units that
    repeat a gap the main agent declined. Those do not count as named."""

    answer: _CriticAnswer
    text: str
    declined: frozenset[int] = frozenset()

    @property
    def counts(self) -> tuple[int, int]:
        missing = len(self.answer.missing_units) - len(self.declined)
        return missing, len(self.answer.reassign_ids or [])

    @property
    def clean(self) -> bool:
        return self.counts == (0, 0)


def _critic_reply(reply: str) -> _CriticReply | None:
    """The first JSON object in the reply that has a list of missing units, as the critic wrote it.
    A weak model may put a sentence before it or a code fence around it."""
    decoder = json.JSONDecoder()
    start = reply.find("{")
    while start != -1:
        try:
            found, end = decoder.raw_decode(reply, start)
        except (ValueError, RecursionError):
            start = reply.find("{", start + 1)
            continue
        try:
            return _CriticReply(_CriticAnswer.model_validate(found), reply[start:end])
        except ValidationError:
            start = reply.find("{", end)
    return None


def _critic_section(source: Path) -> tuple[int, int | None]:
    """The first line of the critic's section of the skill, and its last line, which is None when
    the section runs to the end of the file."""
    lines = source.read_text(encoding="utf-8").split("\n")
    first = next((n for n, line in enumerate(lines) if line.rstrip("\r") == CRITIC_SECTION), None)
    if first is None:
        raise ToolUnavailableError(
            f"The skill's {CRITIC_SOURCE} has no section {CRITIC_SECTION!r}, so muninn cannot "
            "run the final coverage critic."
        )
    after = next((n for n in range(first + 1, len(lines)) if lines[n].startswith("## ")), None)
    return first + 1, after


def _critic_correction(
    reply: _CriticReply,
    round_number: int,
    rounds: int,
    *,
    muninn_starts_hunters: bool = False,
    declines: bool = False,
) -> str:
    hunting = (
        HUNTING_BY_MUNINN
        if muninn_starts_hunters
        else "Start a hunter sub-agent for each planned unit, or for closely related units, and "
        "record each hunter's result in the ledger."
    )
    return (
        "muninn ran the final coverage critic after you stopped, and the critic did not accept "
        f"the coverage. Its reply:\n\n{reply.text}\n\n"
        f"{_declined_line(reply)}"
        "Do this:\n"
        f"- Add each unit in missing_units to {OUTPUT}/coverage-ledger.json as a planned unit. "
        "Derive its id with the coverage_id tool. A unit that is outside the review scope of this "
        "audit, or outside the source boundary, goes in as out_of_scope with the critic's reason "
        "instead, and gets no hunter.\n"
        f"{DECLINE_STEP if declines else ''}"
        f"- {hunting}\n"
        "- Validate any candidate as the skill says.\n"
        "- Handle each id in reassign_ids as the skill says.\n"
        "- Finish again. muninn runs the critic again after you stop.\n\n"
        f"This is coverage round {round_number} of {rounds}."
    )


DECLINE_STEP = (
    "- A unit in missing_units that units of the ledger already cover, covered or candidate, "
    "does not go in: decline it with decline_gap, giving its number in missing_units from 1, the "
    "covering units and how they cover it.\n"
)


def _declined_line(reply: _CriticReply) -> str:
    if not reply.declined:
        return ""
    numbers = ", ".join(str(place + 1) for place in sorted(reply.declined))
    return (
        f"Missing units {numbers} repeat a gap you declined, and muninn does not send them back. "
        "Do nothing for them.\n\n"
    )


def _critic_last_message(reply: _CriticReply, rounds: int) -> str:
    return (
        "muninn ran the final coverage critic after you stopped, and after coverage round "
        f"{rounds} of {rounds} the critic still did not accept the coverage. Its reply:\n\n"
        f"{reply.text}\n\n"
        f"{_declined_line(reply)}"
        f"Set run_status in {OUTPUT}/run-metadata.json to incomplete with the "
        f"incomplete_reason {INCOMPLETE_REASON}, name the units that are still open at the top of "
        "the report, then finish. muninn checks the output folder again after you stop."
    )


def _coverage(
    corrections: int, reply: _CriticReply, gaps: CriticGaps | None = None
) -> CoverageCritic:
    missing, reassign = reply.counts
    return CoverageCritic(
        corrections=corrections,
        missing_units=missing,
        reassign_ids=reassign,
        declined=[] if gaps is None else gaps.declined(),
    )


@dataclass(frozen=True, slots=True)
class _Gated:
    """How the stop gate ended: the last check, what the critic said last, the work rounds and
    whether the critic's last reply named gaps that muninn did not send back because the hunting
    time was over."""

    check: AuditCheck
    coverage: CoverageCritic | None
    open_work: OpenWorkRounds
    critic_unsent: bool = False


def _work_rounds(left: OpenWork, rounds: int) -> OpenWorkRounds:
    return OpenWorkRounds(
        rounds=rounds,
        unfinished_units=len(left.units),
        unrecorded_fingerprints=len(left.fingerprints),
        missing=list(left.missing),
        stale_report=left.stale_report,
    )


def _idle_after(listed: frozenset[tuple[str, ...]] | None, work: OpenWork, idle: int) -> int:
    """The rounds in a row that closed none of the work they were sent, after one more look."""
    if listed is None:
        return idle
    return 0 if listed - work.keys else idle + 1


class _StopGate:
    """muninn's own decision whether an audit is over, whatever run_status the agent wrote. It
    starts on an audit that passed the output check.

    muninn reads the open work of the output folder with no model call: see `read_open_work`. It
    asks the `_ReportWatch` whether REPORT.md is older than the records.

    - With work open, the list goes back to the main conversation as the next task, and the output
      check runs again after the agent stops. This goes on while a round closes at least one item
      of the list it was sent, stops after MAX_IDLE_WORK_ROUNDS rounds in a row that close none,
      and sends at most MAX_WORK_ROUNDS lists in all.
    - With nothing open and the hunting time not over, muninn runs the skill's final coverage
      critic. It is a research sub-agent started like the main agent's own, so it is recorded,
      counted against the budget and held to the limit of sub-agents. A clean reply ends the
      gate, and the audit keeps the status the agent wrote. A reply that names missing units or
      units to reassign goes back to the main conversation, at most `critic_rounds` times. After
      each, the work is read again before the critic is asked again.
    - Work that is not closed, or a critic that is not clean after the last round, ends the audit
      as unfinished. An audit that says incomplete is accepted as it is. One that says complete
      is told to end as incomplete, and the node fails if it still says complete after that. An
      audit that closed its work in reply to that message is not ended: the critic comes next.

    After the hunting time, muninn runs no critic: with nothing open the gate ends and does not
    change the status. `run_audit` does, once the gate has ended: an audit with a unit deferred
    for the limit or for a declined hunter that says complete ends as incomplete
    (`status_after_the_limit`, `status_after_a_decline`), and so does one whose critic's last reply
    named missing units or units to reassign and came after the time was over, so that muninn sent
    nothing back (`status_after_the_critic`). A reply that muninn sent back before the time ran out
    does not count, whatever the agent did with it. A critic that gave no readable reply is not
    asked again.

    Every message goes through the output check again, and a critic that gives no readable reply
    twice fails the node.
    """

    def __init__(  # noqa: PLR0913
        self,
        task: AuditTask,
        subagents: _Subagents,
        conversation: AgentConversation,
        scripts: SkillScripts,
        watch: _ReportWatch,
        gaps: CriticGaps | None = None,
    ) -> None:
        self._task = task
        self._gaps = gaps
        self._subagents = subagents
        self._conversation = conversation
        self._scripts = scripts
        self._watch = watch
        self._rounds = task.node.critic_rounds
        self._folders = task.folders(output_writable=False)
        self.work_rounds = 0

    def run(self, check: AuditCheck) -> _Gated:
        idle = 0
        listed: frozenset[tuple[str, ...]] | None = None
        corrections = 0
        reply: _CriticReply | None = None
        while True:
            work = self._read_work()
            if work:
                idle = _idle_after(listed, work, idle)
                if idle == MAX_IDLE_WORK_ROUNDS or self.work_rounds == MAX_WORK_ROUNDS:
                    self._watch.hold()
                    if check.run_status != "complete":
                        return self._ended(check, corrections, reply)
                    check = self._send(last_work_message(work, self.work_rounds))
                    left = self._read_work()
                    if not left:
                        continue
                    if check.run_status == "complete":
                        raise AuditOutputRefusedError([not_closed_problem(left, self.work_rounds)])
                    return self._ended(check, corrections, reply)
                self.work_rounds += 1
                listed = work.keys
                node = self._task.node
                check = self._send(
                    work_message(
                        work,
                        self.work_rounds,
                        muninn_keeps_ledger=node.bookkeeping == "muninn",
                        muninn_starts_hunters=node.hunters == "muninn",
                    )
                )
                continue
            listed = None
            idle = 0
            asked = None if self._subagents.hunting_over() else self._ask()
            if asked is None:
                return self._ended(check, corrections, reply)
            reply = asked
            if reply.clean or self._subagents.hunting_over():
                return self._ended(check, corrections, reply, critic_unsent=not reply.clean)
            if corrections == self._rounds:
                check = self._end_with_critic_not_clean(check, reply, corrections)
                return self._ended(check, corrections, reply)
            corrections += 1
            check = self._correct(reply, corrections)

    def _correct(self, reply: _CriticReply, corrections: int) -> AuditCheck:
        """Send the critic's reply back as coverage round `corrections`, and remember its missing
        units as the gaps the main agent may decline."""
        if self._gaps is not None:
            self._gaps.send(reply.answer.missing_units)
        return self._send(
            _critic_correction(
                reply,
                corrections,
                self._rounds,
                muninn_starts_hunters=self._task.node.hunters == "muninn",
                declines=self._gaps is not None,
            )
        )

    def _readable(self, reply: _CriticReply | None) -> _CriticReply | None:
        """The reply with the missing units that repeat a declined gap marked as declined, or None
        when it is not usable: a reply that names nothing once those are set aside must give
        reassign_ids as well, as a clean verdict does."""
        if reply is None or self._gaps is None:
            return reply
        marked = replace(reply, declined=self._gaps.declined_places(reply.answer.missing_units))
        if marked.clean and marked.answer.reassign_ids is None:
            return None
        return marked

    def _read_work(self) -> OpenWork:
        if self._subagents.main_stopped():
            self._watch.look()
        return without_fingerprints(
            read_open_work(self._task.output, stale_report=self._watch.stale),
            self._subagents.declined_candidates(),
        )

    def _ended(
        self,
        check: AuditCheck,
        corrections: int,
        reply: _CriticReply | None,
        *,
        critic_unsent: bool = False,
    ) -> _Gated:
        return _Gated(
            check,
            None if reply is None else _coverage(corrections, reply, self._gaps),
            _work_rounds(self._read_work(), self.work_rounds),
            critic_unsent,
        )

    def _send(self, message: str) -> AuditCheck:
        """Send the message, let the agent work, and check the output again. A check that still
        has problems after its corrections fails the node."""
        self._conversation.send(message)
        check = _settled(
            self._conversation,
            self._task.output,
            self._scripts,
            self._subagents.agent_ids,
            self._watch,
            self._subagents.main_stopped,
        )
        if check.problems or check.run_status is None:
            raise AuditOutputRefusedError(check.problems)
        return check

    def _end_with_critic_not_clean(
        self, check: AuditCheck, reply: _CriticReply, corrections: int
    ) -> AuditCheck:
        if check.run_status != "complete":
            return check
        if self._gaps is not None:
            self._gaps.send([])
        check = self._send(_critic_last_message(reply, self._rounds))
        if check.run_status == "complete":
            raise AuditOutputRefusedError(
                [self._not_incomplete(_coverage(corrections, reply, self._gaps))]
            )
        return check

    def _not_incomplete(self, coverage: CoverageCritic) -> str:
        return (
            f"after {plural(self._rounds, 'coverage round')} the final coverage critic still "
            f"named {coverage.named}, and the run did not end as incomplete with the reason "
            f"{INCOMPLETE_REASON}."
        )

    def _ask(self) -> _CriticReply | None:
        """The critic's reply, or None when the hunting time ended before it gave a readable one.
        A critic whose call the API declined is not started again: while the hunting time is open
        its ModelDeclinedError is raised."""
        replies: list[str] = []
        for _ in range(2):
            prompt, attachments = self._request()
            spawned = self._subagents.run("research", prompt, attachments)
            read = None if spawned.failed else self._readable(_critic_reply(spawned.text))
            if read is not None:
                return read
            if self._subagents.hunting_over():
                return None
            if spawned.declined is not None:
                raise spawned.declined
            replies.append(spawned.text)
        last = " ".join(replies[-1].split())[:MAX_UNREADABLE_CHARACTERS]
        raise AuditOutputRefusedError(
            [f"the final coverage critic gave no readable reply twice; the last one began: {last}"]
        )

    def _request(self) -> tuple[str, list[Attachment]]:
        """The critic's prompt and attachments. The skill section is always attached. Each output
        file is attached when the call still fits in the attachment limit, and otherwise the
        prompt tells the critic to read it."""
        first, last = _critic_section(self._task.skill / CRITIC_SOURCE)
        attachments = [
            Attachment(
                path=f"{self._task.skill_root}/{CRITIC_SOURCE}", start_line=first, end_line=last
            )
        ]
        attached: list[str] = []
        left: list[str] = []
        for name in CRITIC_FILES:
            candidate = Attachment(path=f"{OUTPUT}/{name}")
            if self._fits([*attachments, candidate]):
                attachments.append(candidate)
                attached.append(name)
            else:
                left.append(candidate.path)
        note = "" if self._gaps is None else self._gaps.critic_note()
        return _critic_prompt(attached, left, note), attachments

    def _fits(self, attachments: Sequence[Attachment]) -> bool:
        try:
            attached_text(self._folders, attachments)
        except (SandboxError, ValueError, OSError):
            return False
        return True


def _critic_prompt(attached: Sequence[str], left: Sequence[str], note: str = "") -> str:
    parts = [CRITIC_PROMPT]
    if attached:
        which = "attachment is" if len(attached) == 1 else "attachments are"
        parts.append(f"The next {which} the audit's {' and '.join(attached)}.")
    parts += [
        f"{path} is too large to attach, so read it yourself with read_file." for path in left
    ]
    if note:
        parts.append(note)
    parts.append(CRITIC_PROMPT_END)
    return " ".join(parts)
