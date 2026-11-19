import json
from collections import Counter
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from benchmarks.scoring.answers import (
    ANSWER_SETS,
    CASE_ID,
    AnswerFormatError,
    CommitSnapshot,
    ContentSnapshot,
    Origin,
)
from benchmarks.scoring.endpoints import EndpointKey
from muninn.core.checks import HTTP_METHODS
from muninn.core.results import endpoint_key


class Verdict(StrEnum):
    VULNERABLE = "vulnerable"
    PROTECTED = "protected"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Place(_Strict):
    file: str
    line: Annotated[int, Field(ge=1)]

    @model_validator(mode="after")
    def _relative_file(self) -> Self:
        parts = PurePosixPath(self.file).parts
        if not self.file or self.file.startswith("/") or ".." in parts:
            raise ValueError("evidence file is not a relative path")
        return self


class AuthorizationEndpoint(_Strict):
    method: str
    path: str
    verdict: Verdict
    evidence: Annotated[list[Place], Field(min_length=1)]
    note: str | None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.method not in HTTP_METHODS:
            raise ValueError("method is not an upper-case HTTP method the scanner accepts")
        if not self.path.startswith("/"):
            raise ValueError("path does not start with a slash")
        return self

    @property
    def key(self) -> EndpointKey:
        return endpoint_key(self.method, self.path)


class AuthorizationFile(_Strict):
    format_version: Literal[1]
    project: Annotated[str, Field(min_length=1)]
    service: Annotated[str, Field(min_length=1)]
    cell: Annotated[str, Field(pattern=r"^[a-z0-9_]+$")] | None = None
    origin: Origin
    snapshot: Annotated[CommitSnapshot | ContentSnapshot, Field(discriminator="kind")]
    endpoints: Annotated[list[AuthorizationEndpoint], Field(min_length=1)]

    @model_validator(mode="after")
    def _unique_endpoints(self) -> Self:
        counts = Counter(endpoint.key for endpoint in self.endpoints)
        if any(count > 1 for count in counts.values()):
            raise ValueError("an endpoint appears twice after normalizing")
        return self


class AuthorizationCase(_Strict):
    id: str
    answers: AuthorizationFile

    @property
    def snapshot(self) -> str:
        snapshot = self.answers.snapshot
        prefix = "commit" if snapshot.kind == "commit" else "content-sha256"
        return f"{prefix}:{snapshot.value}"


def parse_authorization(text: str) -> AuthorizationFile:
    try:
        return AuthorizationFile.model_validate(json.loads(text))
    except json.JSONDecodeError as error:
        raise AnswerFormatError("not valid JSON") from error
    except ValidationError as error:
        problems = (f"{'.'.join(map(str, e['loc'])) or 'file'}: {e['msg']}" for e in error.errors())
        raise AnswerFormatError("; ".join(problems)) from error


def load_authorization_case(path: Path) -> AuthorizationCase:
    if not CASE_ID.fullmatch(path.stem):
        raise AnswerFormatError(f"{path.name}: the file name is not a usable case id")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise AnswerFormatError(f"{path}: {error}") from error
    try:
        return AuthorizationCase(id=path.stem, answers=parse_authorization(text))
    except AnswerFormatError as error:
        raise AnswerFormatError(f"{path.name}: {error}") from error


def authorization_dir(data_root: Path, answer_set: str) -> Path:
    return data_root / answer_set / "authorization"


def load_authorization_cases(data_root: Path, answer_set: str) -> list[AuthorizationCase]:
    if answer_set not in ANSWER_SETS:
        raise AnswerFormatError(f"unknown set {answer_set!r}; use one of {', '.join(ANSWER_SETS)}")
    paths = sorted(authorization_dir(data_root, answer_set).glob("*.json"))
    return [load_authorization_case(path) for path in paths]
