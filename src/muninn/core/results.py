import json
import posixpath
import re
from abc import abstractmethod
from collections.abc import Callable, Collection, Hashable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field
from pydantic_core import to_jsonable_python

from muninn.core.audit import ScriptRun
from muninn.core.models import JsonObject, NodeStatus

_PARAMETER_SEGMENT = re.compile(r"\{[^{}]*\}|<[^<>]*>|:[A-Za-z_][\w-]*")
_SLASHES = re.compile(r"/{2,}")
_ENTRY_AT = re.compile(r"(\w+)\[(\d+)\]")
PLACEHOLDER = re.compile(r"\{([A-Za-z_][\w.-]*)\}")

type InSource = Callable[["Evidence"], bool]


def normalize_path(path: str) -> str:
    bare = path.strip().split("?", 1)[0].split("#", 1)[0]
    segments = [
        "{}" if _PARAMETER_SEGMENT.fullmatch(segment) else segment
        for segment in _SLASHES.sub("/", "/" + bare).split("/")
    ]
    joined = "/".join(segments)
    return joined.rstrip("/") or "/"


def endpoint_key(method: str, path: str) -> tuple[str, str]:
    """What makes two endpoints the same: the method, and the path with placeholder names erased."""
    return method.strip().upper(), PLACEHOLDER.sub("{}", normalize_path(path))


@dataclass(frozen=True, slots=True)
class Issue:
    """A rule the result breaks. `where` points into the result, as `endpoints[1].path`."""

    where: str
    message: str

    def to_json(self) -> JsonObject:
        return {"where": self.where, "message": self.message}

    def entry(self) -> tuple[str, int] | None:
        """The list field and index of the entry `where` starts with, or None if it names none."""
        found = _ENTRY_AT.match(self.where)
        return None if found is None else (found[1], int(found[2]))


class NodeResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: ClassVar[str]
    version: ClassVar[int]
    merges_passes: ClassVar[bool] = False

    @classmethod
    def schema_id(cls) -> str:
        return f"{cls.name}/{cls.version}"

    def to_json(self) -> JsonObject:
        return {"schema": self.schema_id(), **self.model_dump(mode="json", by_alias=True)}

    @classmethod
    def from_json(cls, data: JsonObject) -> Self:
        body = dict(data)
        found = body.pop("schema", None)
        if found != cls.schema_id():
            raise ValueError(f"expected schema {cls.schema_id()!r}, found {found!r}")
        return cls.model_validate(body)

    def entry_count(self) -> int:
        """The entries the result holds: the total length of its list fields."""
        return sum(len(value) for value in vars(self).values() if isinstance(value, list))

    def entry_identity(self, entry: Any) -> Hashable:
        """What makes two entries of a list field the same entry. By default, all of the entry."""
        return json.dumps(to_jsonable_python(entry), sort_keys=True)

    def with_passing_entries_of(self, earlier: Self, flagged: Collection[tuple[str, int]]) -> Self:
        """This result with the entries of `earlier` that it leaves out and that passed the checks.

        `flagged` holds the `(field, index)` of the entries of `earlier` an issue points at. In each
        list field the entries come in the order of `earlier`: where this result has entries of the
        same identity, they stand in place of the earlier one, and the entries it has beyond those
        come last. Returns this result itself when nothing is put back.
        """
        merged: dict[str, list[Any]] = {}
        put_back = 0
        for field, mine in vars(self).items():
            if not isinstance(mine, list):
                continue
            theirs = getattr(earlier, field)
            later: dict[Hashable, list[Any]] = {}
            for entry in mine:
                later.setdefault(self.entry_identity(entry), []).append(entry)
            kept: list[Any] = []
            placed: set[Hashable] = set()
            for index, entry in enumerate(theirs):
                identity = earlier.entry_identity(entry)
                if identity in later:
                    if identity not in placed:
                        placed.add(identity)
                        kept += later[identity]
                elif (field, index) not in flagged:
                    kept.append(entry)
                    put_back += 1
            kept += [entry for entry in mine if self.entry_identity(entry) not in placed]
            merged[field] = kept
        return self.model_copy(update=merged) if put_back else self

    def for_later_nodes(self) -> JsonObject:
        """What a node that runs after this one sees of the result."""
        return self.to_json()

    def second_look_question(
        self, earlier: Mapping[str, JsonObject], read_files: Collection[str]
    ) -> str | None:
        """A question to ask the node once after this result is in, or None.

        `read_files` are the normalized paths the node read in this run.
        """
        return None

    def with_second_look(self, later: Self) -> Self:
        """This result with the entries of the answer to the second look added."""
        return self

    def with_later_pass(self, later: Self, in_source: InSource) -> Self:
        """This result, kept from earlier passes, with what a later pass of the node added.

        `in_source` says whether a cited file and line exist in the project source.
        """
        raise NotImplementedError(f"{self.schema_id()} cannot merge the results of several passes")


class ResultInParts(NodeResult):
    """A result too long for one answer: the model gives it in parts and muninn merges them."""

    part_size: ClassVar[int]
    list_where: ClassVar[str]

    @classmethod
    @abstractmethod
    def answer_schema(cls) -> type[BaseModel]:
        """What the model fills in for one part."""

    @classmethod
    @abstractmethod
    def empty(cls) -> Self:
        """The result before any part is in."""

    @classmethod
    @abstractmethod
    def wanted(cls, earlier: Mapping[str, JsonObject]) -> list[str]:
        """The names of the entries the result must have, in order."""

    @classmethod
    @abstractmethod
    def read_answer(cls, answer: BaseModel, wanted: Sequence[str]) -> tuple[Self, list[Issue]]:
        """Turn one answer into entries. An entry that cannot be read, or that is not among the
        wanted names, is left out and reported."""

    @abstractmethod
    def merged_with(self, later: Self) -> Self:
        """Entries of `later` replace the entries of the same name. New ones come last."""

    @abstractmethod
    def left_out(self, wanted: Sequence[str]) -> list[str]:
        """The wanted names that have no entry yet."""


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file: str
    line: int = Field(ge=1)


DataType = Literal["string", "integer", "number", "boolean", "array", "object", "file", "unknown"]


class Member(BaseModel):
    """A named input of an endpoint, as OpenAPI describes parameters and schema properties."""

    model_config = ConfigDict(extra="forbid")

    name: str
    type: DataType
    required: bool
    description: str
    evidence: list[Evidence]


class Parameter(Member):
    # "in" is a Python keyword, and OpenAPI spells the key that way.
    location: Literal["path", "query", "header", "cookie"] = Field(alias="in")


class RequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    media_type: str
    fields: list[Member]


class ListedEndpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: str
    path: str
    summary: str
    evidence: list[Evidence]
    parameters: list[Parameter]
    request_body: RequestBody | None


class Endpoints(NodeResult):
    """The HTTP endpoints of the project, found before anyone judges their access."""

    name: ClassVar[str] = "endpoints"
    version: ClassVar[int] = 2

    endpoints: list[ListedEndpoint]

    def entry_identity(self, entry: ListedEndpoint) -> Hashable:
        return endpoint_key(entry.method, entry.path)


def listed_name(endpoint: ListedEndpoint) -> str:
    return f"{endpoint.method.strip()} {endpoint.path.strip()}"


def earlier_listed(
    earlier: Mapping[str, JsonObject],
) -> dict[tuple[str, str], ListedEndpoint] | None:
    """The endpoints of the earlier `endpoints` results by key, the first spelling of each.

    None when no earlier result is an `endpoints` result.
    """
    results = [
        Endpoints.from_json(saved)
        for saved in earlier.values()
        if saved.get("schema") == Endpoints.schema_id()
    ]
    if not results:
        return None
    listed: dict[tuple[str, str], ListedEndpoint] = {}
    for result in results:
        for endpoint in result.endpoints:
            listed.setdefault(endpoint_key(endpoint.method, endpoint.path), endpoint)
    return listed


class AuthenticatedEndpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: str
    path: str
    access: Literal["public", "authenticated", "unknown"]
    reason: str
    found_by: str
    evidence: list[Evidence]


class EndpointAuth(NodeResult):
    """Which HTTP endpoints of the project need a login, and which do not."""

    name: ClassVar[str] = "endpoint-auth"
    version: ClassVar[int] = 1

    endpoints: list[AuthenticatedEndpoint]

    def entry_identity(self, entry: AuthenticatedEndpoint) -> Hashable:
        return endpoint_key(entry.method, entry.path)


class EndpointRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: str
    path: str


HARDENING_CWES: frozenset[int] = frozenset(
    {204, 209, 215, 307, 312, 321, 328, 330, 400, 532, 613, 614, 770, 798, 916, 942, 1004, 1021}
)


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    kind: str
    cwe: int = Field(ge=1)
    location: Evidence
    endpoint: EndpointRef | None
    reason: str
    evidence: list[Evidence]

    @property
    def is_hardening(self) -> bool:
        return self.cwe in HARDENING_CWES


class Findings(NodeResult):
    """The security vulnerabilities found in the project, each tied to a line of code."""

    name: ClassVar[str] = "findings"
    version: ClassVar[int] = 1
    merges_passes: ClassVar[bool] = True

    findings: list[Finding]

    def entry_identity(self, entry: Finding) -> Hashable:
        return normalized_file(entry.location.file), entry.location.line, entry.cwe

    def second_look_question(
        self, earlier: Mapping[str, JsonObject], read_files: Collection[str]
    ) -> str | None:
        """Ask about the `missing` controls of the earlier controls tables that no finding covers.

        A lead is one evidence line of one `missing` cell, in a file the node read. A finding
        covers it when it is in the same file, within `COVER_LINES` lines, and has a CWE of that
        control.
        """
        tables = [
            table
            for saved in earlier.values()
            if isinstance(table := parse_result(saved), EndpointControls)
        ]
        leads = [
            f"- {endpoint.method} {endpoint.path}, {control}: {cited.file}:{cited.line}"
            for table in tables
            for endpoint in table.endpoints
            for control, cell in endpoint.controls.cells()
            if cell.verdict == "missing"
            for cited in cell.evidence
            if posixpath.normpath(cited.file) in read_files and not self._covers(control, cited)
        ]
        if not leads:
            return None
        return (
            "The controls result marked these controls as missing, and your findings have "
            "nothing for them at these lines:\n"
            + "\n".join(dict.fromkeys(leads))
            + "\n\nLook at each line again. Add a finding for each one that is a real flaw, "
            "with the CWE of the checklist item that fits. Leave out the ones where the code "
            "shows the flaw is not there. Give only the findings you add. muninn keeps the "
            "findings you already gave."
        )

    def _covers(self, control: str, lead: Evidence) -> bool:
        file = posixpath.normpath(lead.file)
        return any(
            posixpath.normpath(finding.location.file) == file
            and abs(finding.location.line - lead.line) <= COVER_LINES
            and finding.cwe in CONTROL_CWES[control]
            for finding in self.findings
        )

    def with_second_look(self, later: Self) -> Self:
        """The findings of `later` come last, except those the result already has."""
        kept = list(self.findings)
        seen = {_finding_key(finding) for finding in kept}
        for finding in later.findings:
            if _finding_key(finding) not in seen:
                seen.add(_finding_key(finding))
                kept.append(finding)
        return type(self)(findings=kept)

    def with_later_pass(self, later: Self, in_source: InSource) -> Self:
        """The findings of `later` come last, except those that repeat a kept finding.

        A finding repeats another when it has the same file and CWE and a line at most
        `SAME_FINDING_LINES` away. Only a kept finding whose location is in the source
        suppresses a repeat. Findings of `later` never drop each other.
        """
        added = [
            finding
            for finding in later.findings
            if not any(
                _same_finding(kept, finding) and in_source(kept.location) for kept in self.findings
            )
        ]
        return type(self)(findings=[*self.findings, *added])


def normalized_file(path: str) -> str:
    path = path.replace("\\", "/")
    while path.startswith(("./", "/")):
        path = path.removeprefix("./").lstrip("/")
    return path


def _same_finding(kept: Finding, other: Finding) -> bool:
    return (
        kept.cwe == other.cwe
        and normalized_file(kept.location.file) == normalized_file(other.location.file)
        and abs(kept.location.line - other.location.line) <= SAME_FINDING_LINES
    )


def _finding_key(finding: Finding) -> tuple[str, int, int]:
    return posixpath.normpath(finding.location.file), finding.location.line, finding.cwe


Verdict = Literal["present", "missing", "not_applicable"]
EndpointKind = Literal[
    "login",
    "registration",
    "credential_reset",
    "read",
    "list",
    "create",
    "update",
    "delete",
    "upload",
    "download",
    "payment",
    "state_change",
    "admin",
    "other",
]
CONTROL_NAMES = (
    "login",
    "ownership",
    "role",
    "injection",
    "file",
    "fields",
    "output",
    "response",
    "attempts",
    "enumeration",
    "tokens",
    "workflow",
    "csrf",
)

CONTROL_CWES: Mapping[str, frozenset[int]] = {
    "login": frozenset({306}),
    "ownership": frozenset({639}),
    "role": frozenset({862, 863, 807}),
    "injection": frozenset({89, 78, 94, 1336, 502, 611, 1236}),
    "file": frozenset({22, 434}),
    "fields": frozenset({915}),
    "output": frozenset({79, 601, 918}),
    "response": frozenset({200, 532}),
    "attempts": frozenset({307}),
    "enumeration": frozenset({204}),
    "tokens": frozenset({330, 640, 613}),
    "workflow": frozenset({840}),
    "csrf": frozenset({352}),
}
COVER_LINES = 3
SAME_FINDING_LINES = 10


class ControlVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Verdict
    evidence: list[Evidence]


class Controls(BaseModel):
    model_config = ConfigDict(extra="forbid")

    login: ControlVerdict
    ownership: ControlVerdict
    role: ControlVerdict
    injection: ControlVerdict
    file: ControlVerdict
    fields: ControlVerdict
    output: ControlVerdict
    response: ControlVerdict
    attempts: ControlVerdict
    enumeration: ControlVerdict
    tokens: ControlVerdict
    workflow: ControlVerdict
    csrf: ControlVerdict

    def cells(self) -> list[tuple[str, ControlVerdict]]:
        return [(name, getattr(self, name)) for name in CONTROL_NAMES]


class ControlledEndpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: str
    path: str
    kinds: list[EndpointKind]
    controls: Controls


class AnswerControls(BaseModel):
    model_config = ConfigDict(extra="forbid")

    login: str
    ownership: str
    role: str
    injection: str
    file: str
    fields: str
    output: str
    response: str
    attempts: str
    enumeration: str
    tokens: str
    workflow: str
    csrf: str


class AnswerEndpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: str
    path: str
    kinds: list[EndpointKind]
    controls: AnswerControls


class EndpointControlsAnswer(BaseModel):
    """What the model writes: each control as the verdict, then `file:line` items, as one string."""

    model_config = ConfigDict(extra="forbid")

    endpoints: list[AnswerEndpoint]


_CELL_GRAMMAR = (
    "write the verdict (present, missing, or not_applicable) and then zero or more file:line "
    "items, all separated by spaces, as in 'missing auth.py:38'"
)
_EVIDENCE_ITEM = re.compile(r"\s+(?P<file>\S(?:.*?\S)?):(?P<line>[0-9]{1,9})(?=\s|\Z)")


def _read_cell(text: str) -> ControlVerdict | None:
    stripped = text.strip()
    verdict = stripped.split(maxsplit=1)[0] if stripped else ""
    if verdict not in get_args(Verdict):
        return None
    rest = stripped[len(verdict) :]
    items = list(_EVIDENCE_ITEM.finditer(rest))
    if "".join(item.group() for item in items) != rest:
        return None
    lines = [int(item["line"]) for item in items]
    if min(lines, default=1) < 1:
        return None
    evidence = [
        {"file": item["file"], "line": line} for item, line in zip(items, lines, strict=True)
    ]
    return ControlVerdict.model_validate({"verdict": verdict, "evidence": evidence})


def _named_key(name: str) -> tuple[str, str]:
    method, _, path = name.strip().partition(" ")
    return endpoint_key(method, path)


class EndpointControls(ResultInParts):
    """For every endpoint, what it does and whether each control is there."""

    name: ClassVar[str] = "endpoint-controls"
    version: ClassVar[int] = 1
    part_size: ClassVar[int] = 25
    list_where: ClassVar[str] = "endpoints"

    endpoints: list[ControlledEndpoint]

    @classmethod
    def answer_schema(cls) -> type[BaseModel]:
        return EndpointControlsAnswer

    @classmethod
    def empty(cls) -> Self:
        return cls(endpoints=[])

    @classmethod
    def wanted(cls, earlier: Mapping[str, JsonObject]) -> list[str]:
        """The endpoints of the earlier `endpoints` results as `METHOD path`, each once."""
        listed = earlier_listed(earlier)
        return [] if listed is None else [listed_name(endpoint) for endpoint in listed.values()]

    @classmethod
    def read_answer(cls, answer: BaseModel, wanted: Sequence[str]) -> tuple[Self, list[Issue]]:
        """Parse the cells of an answer. An entry with an unreadable cell, or for an endpoint
        that is not wanted, is left out."""
        if not isinstance(answer, EndpointControlsAnswer):
            raise TypeError(f"expected an EndpointControlsAnswer, got {type(answer).__name__}")
        kept: list[ControlledEndpoint] = []
        issues: list[Issue] = []
        given: set[tuple[str, str]] = set()
        asked = {_named_key(name) for name in wanted}
        for index, entry in enumerate(answer.endpoints):
            key = endpoint_key(entry.method, entry.path)
            if key not in asked:
                issues.append(
                    Issue(
                        f"endpoints[{index}]",
                        f"{entry.method} {entry.path} is not an endpoint muninn asked for; "
                        "give only the endpoints muninn names",
                    )
                )
                continue
            if key in given:
                issues.append(
                    Issue(
                        f"endpoints[{index}]",
                        f"{entry.method} {entry.path} appears twice in this answer; "
                        "give each endpoint once",
                    )
                )
                continue
            given.add(key)
            cells = {name: _read_cell(getattr(entry.controls, name)) for name in CONTROL_NAMES}
            unreadable = [name for name, cell in cells.items() if cell is None]
            issues += [
                Issue(
                    f"endpoints[{index}].controls.{name}",
                    f"{entry.method} {entry.path}, {name}: {getattr(entry.controls, name)!r} "
                    f"cannot be read; {_CELL_GRAMMAR}; give this endpoint again",
                )
                for name in unreadable
            ]
            if not unreadable:
                controls = Controls.model_validate(cells)
                kept.append(
                    ControlledEndpoint(
                        method=entry.method, path=entry.path, kinds=entry.kinds, controls=controls
                    )
                )
        return cls(endpoints=kept), issues

    def lacking_authorization(self) -> list[ControlledEndpoint]:
        """Endpoints that need a login and lack an ownership check or a role check."""
        return [
            endpoint
            for endpoint in self.endpoints
            if endpoint.controls.login.verdict == "present"
            and "missing" in (endpoint.controls.ownership.verdict, endpoint.controls.role.verdict)
        ]

    def merged_with(self, later: Self) -> Self:
        """Entries of `later` replace entries of the same endpoint. New ones come last."""
        entries = {endpoint_key(e.method, e.path): e for e in self.endpoints}
        entries.update({endpoint_key(e.method, e.path): e for e in later.endpoints})
        return type(self)(endpoints=list(entries.values()))

    def left_out(self, wanted: Sequence[str]) -> list[str]:
        have = {endpoint_key(e.method, e.path) for e in self.endpoints}
        return [name for name in wanted if _named_key(name) not in have]

    def for_later_nodes(self) -> JsonObject:
        """Every endpoint with its kinds, and for each control that is `missing`, its evidence."""
        return {
            "schema": self.schema_id(),
            "endpoints": [
                {
                    "method": endpoint.method,
                    "path": endpoint.path,
                    "kinds": list(endpoint.kinds),
                    "missing": {
                        control: [f"{cited.file}:{cited.line}" for cited in cell.evidence]
                        for control, cell in endpoint.controls.cells()
                        if cell.verdict == "missing"
                    },
                }
                for endpoint in self.endpoints
            ],
        }


class Report(NodeResult):
    """A short written summary of the earlier results, for a person to read."""

    name: ClassVar[str] = "report"
    version: ClassVar[int] = 1

    text: str


class FindingReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    finding: int = Field(ge=1)
    title: str
    cvss_v3_1: str
    cvss_v4_0: str
    cvss_reason: str
    impact: str
    reproduction: str
    remediation: str


class FindingReports(NodeResult):
    """One report for each finding: its CVSS vectors, impact, reproduction, and fix."""

    name: ClassVar[str] = "finding-reports"
    version: ClassVar[int] = 1

    reports: list[FindingReport]

    def entry_identity(self, entry: FindingReport) -> Hashable:
        return entry.finding


class ToolOutput(NodeResult):
    """What a tool printed, as the one JSON value it printed, and the name of the tool."""

    name: ClassVar[str] = "tool-output"
    version: ClassVar[int] = 1

    tool: str
    output: Any


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


class DeclinedGap(BaseModel):
    """A missing unit of muninn's final coverage critic that the main agent declined as already
    covered: the four words that name it, the coverage IDs of the units that cover it, and why."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    surface: str
    boundary: str
    subsystem: str
    attack_class: str
    covered_by: list[str]
    reason: str


class CoverageCritic(BaseModel):
    """What muninn's final coverage critic did: how many times muninn sent its list back to the
    main agent, what its last reply named apart from the gaps the main agent had declined, and
    those declined gaps."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    corrections: int = Field(ge=0)
    missing_units: int = Field(ge=0)
    reassign_ids: int = Field(ge=0)
    declined: list[DeclinedGap] = Field(default_factory=list, exclude_if=lambda value: not value)

    @property
    def named(self) -> str:
        missing = plural(self.missing_units, "missing unit")
        return f"{missing} and {plural(self.reassign_ids, 'unit')} to reassign"


class OpenWorkRounds(BaseModel):
    """What muninn's open-work rounds did: how many times it sent the unfinished work of the
    output folder back to the main agent, and what was still open when the audit ended. `missing`
    names what the output lacked then: architecture.md, coverage units, REPORT.md. `stale_report`
    says that REPORT.md was there and older than the records."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    rounds: int = Field(ge=0)
    unfinished_units: int = Field(ge=0)
    unrecorded_fingerprints: int = Field(ge=0)
    missing: list[str]
    stale_report: bool = False


class HuntingLimit(BaseModel):
    """What the hunting time of an audit node did: the limit in minutes, whether the clock reached
    it, how many units the ledger defers for it at the end, and how many hunters muninn refused."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    minutes: float = Field(gt=0)
    reached: bool
    deferred_units: int = Field(ge=0)
    refused_hunters: int = Field(ge=0)


class AuditOutput(NodeResult):
    """A finished audit: how it ended, how many records it holds, and what the validators said.

    `model_retries` counts the retries of the main conversation's model calls, and is left out of
    the saved result when there were none. Each sub-agent's own count is in its record.

    `stopped_by` is the first line of the error that ended the main conversation, for an audit
    that muninn kept as incomplete from what its output folder held when that error stopped it. It
    marks a kept result: the node of such a result failed with that error. It is left out of the
    saved result when the audit ended on its own."""

    name: ClassVar[str] = "audit-output"
    version: ClassVar[int] = 1

    run_status: str
    incomplete_reason: str | None
    records: dict[str, int]
    subagents: int = Field(ge=0)
    ledger: ScriptRun | None
    findings: ScriptRun | None
    files: list[str]
    coverage_critic: CoverageCritic | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    open_work: OpenWorkRounds | None = Field(default=None, exclude_if=lambda value: value is None)
    hunting: HuntingLimit | None = Field(default=None, exclude_if=lambda value: value is None)
    model_retries: int = Field(default=0, ge=0, exclude_if=lambda value: value == 0)
    stopped_by: str | None = Field(default=None, exclude_if=lambda value: value is None)


RESULT_SCHEMAS: dict[str, type[NodeResult]] = {
    schema.name: schema
    for schema in (
        Endpoints,
        EndpointAuth,
        EndpointControls,
        Findings,
        Report,
        FindingReports,
        ToolOutput,
        AuditOutput,
    )
}


def parse_result(saved: JsonObject) -> NodeResult | None:
    """The result a saved JSON holds, or None when its schema is unknown or it does not validate."""
    schema = saved.get("schema")
    if not isinstance(schema, str):
        return None
    result_type = RESULT_SCHEMAS.get(schema.rpartition("/")[0])
    if result_type is None:
        return None
    try:
        return result_type.from_json(saved)
    except ValueError:
        return None


def audit_output(status: NodeStatus, saved: JsonObject | None) -> AuditOutput | None:
    """The audit output a node holds: its saved result when the node succeeded, or when the
    result has `stopped_by`, the mark of a result kept from an audit that an error stopped."""
    if saved is None:
        return None
    output = parse_result(saved)
    if not isinstance(output, AuditOutput):
        return None
    return output if status is NodeStatus.SUCCEEDED or output.stopped_by is not None else None


def has_audit_output(status: NodeStatus, saved: JsonObject | None) -> bool:
    """Whether a node holds an audit output: it succeeded, or it kept a result."""
    return status is NodeStatus.SUCCEEDED or audit_output(status, saved) is not None


def holds_kept_result(status: NodeStatus, saved: JsonObject | None) -> bool:
    """Whether a node that did not succeed kept the result of an audit that an error stopped."""
    return status is not NodeStatus.SUCCEEDED and audit_output(status, saved) is not None
