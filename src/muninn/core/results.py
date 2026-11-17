import re
from typing import ClassVar, Literal, Self

from pydantic import BaseModel, ConfigDict, Field

from muninn.core.models import JsonObject

_PARAMETER_SEGMENT = re.compile(r"\{[^{}]*\}|<[^<>]*>|:[A-Za-z_][\w-]*")
_SLASHES = re.compile(r"/{2,}")


def normalize_path(path: str) -> str:
    bare = path.strip().split("?", 1)[0].split("#", 1)[0]
    segments = [
        "{}" if _PARAMETER_SEGMENT.fullmatch(segment) else segment
        for segment in _SLASHES.sub("/", "/" + bare).split("/")
    ]
    joined = "/".join(segments)
    return joined.rstrip("/") or "/"


class NodeResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: ClassVar[str]
    version: ClassVar[int]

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


class EndpointRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    method: str
    path: str


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    kind: str
    cwe: int = Field(ge=1)
    location: Evidence
    endpoint: EndpointRef | None
    reason: str
    evidence: list[Evidence]


class Findings(NodeResult):
    """The security vulnerabilities found in the project, each tied to a line of code."""

    name: ClassVar[str] = "findings"
    version: ClassVar[int] = 1

    findings: list[Finding]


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


RESULT_SCHEMAS: dict[str, type[NodeResult]] = {
    schema.name: schema for schema in (Endpoints, EndpointAuth, Findings, Report, FindingReports)
}
