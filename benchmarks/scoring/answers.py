import json
import re
from collections import Counter
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from benchmarks.scoring.endpoints import Access, EndpointKey, normalize_endpoint

FORMAT_VERSION = 1
HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
ANSWER_SETS = ("dev", "holdout")

COMMIT = r"^[0-9a-f]{40}$"
SHA256 = r"^[0-9a-f]{64}$"


class AnswerFormatError(Exception):
    pass


class AnswerStatus(StrEnum):
    AUTHENTICATED = "authenticated"
    EXPLICIT_PUBLIC = "explicit_public"
    NO_CHECK_FOUND = "no_check_found"
    UNKNOWN = "unknown"
    UNDECIDED = "undecided"

    @property
    def access(self) -> Access | None:
        return _ACCESS_BY_STATUS[self]


_ACCESS_BY_STATUS: dict[AnswerStatus, Access | None] = {
    AnswerStatus.AUTHENTICATED: "authenticated",
    AnswerStatus.EXPLICIT_PUBLIC: "public",
    AnswerStatus.NO_CHECK_FOUND: "public",
    AnswerStatus.UNKNOWN: "unknown",
    AnswerStatus.UNDECIDED: None,
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Origin(_Strict):
    repository: str | None
    commit: Annotated[str, Field(pattern=COMMIT)] | None
    path: str


class CommitSnapshot(_Strict):
    kind: Literal["commit"]
    value: Annotated[str, Field(pattern=COMMIT)]


class ContentSnapshot(_Strict):
    kind: Literal["content-sha256"]
    value: Annotated[str, Field(pattern=SHA256)]


class Evidence(_Strict):
    file: str
    line: Annotated[int, Field(ge=1)]
    kind: Literal["auth_check", "public_declaration", "route", "network_location_check", "other"]

    @model_validator(mode="after")
    def _relative_file(self) -> Self:
        parts = PurePosixPath(self.file).parts
        if not self.file or self.file.startswith("/") or ".." in parts:
            raise ValueError("evidence file is not a relative path")
        return self


class WeakAuth(_Strict):
    file: str
    line: Annotated[int, Field(ge=1)]
    is_confirmed: bool


class AnswerEndpoint(_Strict):
    method: str
    path: str
    status: AnswerStatus
    evidence: Annotated[list[Evidence], Field(min_length=1)]
    sensitivity_note: str | None
    note: str | None
    labeled_by: str
    is_confirmed: bool
    weak_auth: WeakAuth | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.method not in HTTP_METHODS:
            raise ValueError("method is not an upper-case HTTP method")
        if not self.path.startswith("/"):
            raise ValueError("path does not start with a slash")
        if self.status is AnswerStatus.UNDECIDED and self.is_confirmed:
            raise ValueError("an undecided endpoint cannot be confirmed")
        return self

    @property
    def key(self) -> EndpointKey:
        return normalize_endpoint(self.method, self.path)


class AnswerFile(_Strict):
    format_version: Literal[1]
    project: Annotated[str, Field(min_length=1)]
    service: Annotated[str, Field(min_length=1)]
    cell: Annotated[str, Field(pattern=r"^[a-z0-9_]+$")] | None = None
    origin: Origin
    snapshot: Annotated[CommitSnapshot | ContentSnapshot, Field(discriminator="kind")]
    endpoints: Annotated[list[AnswerEndpoint], Field(min_length=1)]

    @model_validator(mode="after")
    def _unique_endpoints(self) -> Self:
        counts = Counter(endpoint.key for endpoint in self.endpoints)
        if any(count > 1 for count in counts.values()):
            raise ValueError("an endpoint appears twice after normalizing")
        return self


class Case(_Strict):
    id: str
    answers: AnswerFile

    @property
    def snapshot(self) -> str:
        snapshot = self.answers.snapshot
        prefix = "commit" if snapshot.kind == "commit" else "content-sha256"
        return f"{prefix}:{snapshot.value}"


_CASE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def parse_answers(text: str) -> AnswerFile:
    try:
        return AnswerFile.model_validate(json.loads(text))
    except json.JSONDecodeError as error:
        raise AnswerFormatError("not valid JSON") from error
    except ValidationError as error:
        problems = (f"{'.'.join(map(str, e['loc'])) or 'file'}: {e['msg']}" for e in error.errors())
        raise AnswerFormatError("; ".join(problems)) from error


def load_case(path: Path) -> Case:
    if not _CASE_ID.fullmatch(path.stem):
        raise AnswerFormatError(f"{path.name}: the file name is not a usable case id")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise AnswerFormatError(f"{path}: {error}") from error
    try:
        return Case(id=path.stem, answers=parse_answers(text))
    except AnswerFormatError as error:
        raise AnswerFormatError(f"{path.name}: {error}") from error


def answers_dir(data_root: Path, answer_set: str) -> Path:
    return data_root / answer_set / "answers"


def load_cases(data_root: Path, answer_set: str) -> list[Case]:
    if answer_set not in ANSWER_SETS:
        raise AnswerFormatError(f"unknown set {answer_set!r}; use one of {', '.join(ANSWER_SETS)}")
    return [load_case(path) for path in sorted(answers_dir(data_root, answer_set).glob("*.json"))]
