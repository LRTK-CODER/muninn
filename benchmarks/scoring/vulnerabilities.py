import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from benchmarks.scoring.answers import ANSWER_SETS, CASE_ID, COMMIT, AnswerFormatError

PROVENANCE = "PROVENANCE.json"
HUMAN = "human"


def normalize_file(path: str) -> str:
    """RealVuln's path normal form: forward slashes, no leading `./`, no leading `/`."""
    path = path.replace("\\", "/")
    while path.startswith(("./", "/")):
        path = path.removeprefix("./").lstrip("/")
    return path


class _Lenient(BaseModel):
    """RealVuln adds fields over time, so unknown keys are ignored and missing ones are errors."""

    model_config = ConfigDict(extra="ignore", frozen=True)


class Span(_Lenient):
    start_line: int | None = None
    end_line: int | None = None


class Place(Span):
    file: str

    @field_validator("file")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return normalize_file(value)


class Entry(_Lenient):
    id: str
    is_vulnerable: bool
    vulnerability_class: str | None = None
    primary_cwe: str | None = None
    acceptable_cwes: list[str]
    file: str
    location: Span = Field(default_factory=Span)
    acceptable_locations: list[Place] = Field(default_factory=list)
    scoring: Literal["scored", "non_scoring"] = "scored"

    @field_validator("file")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return normalize_file(value)

    @property
    def is_scored(self) -> bool:
        return self.scoring == "scored"

    @property
    def main_cwe(self) -> int | None:
        digits = (self.primary_cwe or "").removeprefix("CWE-")
        return int(digits) if digits.isascii() and digits.isdigit() else None

    @property
    def places(self) -> list[Place]:
        primary = Place(file=self.file, **self.location.model_dump())
        return [primary, *self.acceptable_locations]


class VulnerabilityAnswers(_Lenient):
    repo_id: str
    repo_url: str | None
    commit_sha: Annotated[str, Field(pattern=COMMIT)] | None
    authorship_model: str | None = None
    findings: list[Entry]


class VulnerabilityCase(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    answers: VulnerabilityAnswers

    @property
    def author(self) -> str:
        return self.answers.authorship_model or HUMAN


def parse_vulnerability_answers(text: str) -> VulnerabilityAnswers:
    try:
        return VulnerabilityAnswers.model_validate(json.loads(text))
    except json.JSONDecodeError as error:
        raise AnswerFormatError("not valid JSON") from error
    except ValidationError as error:
        problems = (f"{'.'.join(map(str, e['loc'])) or 'file'}: {e['msg']}" for e in error.errors())
        raise AnswerFormatError("; ".join(problems)) from error


def load_vulnerability_case(path: Path) -> VulnerabilityCase:
    if not CASE_ID.fullmatch(path.stem):
        raise AnswerFormatError(f"{path.name}: the file name is not a usable case id")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise AnswerFormatError(f"{path}: {error}") from error
    try:
        return VulnerabilityCase(id=path.stem, answers=parse_vulnerability_answers(text))
    except AnswerFormatError as error:
        raise AnswerFormatError(f"{path.name}: {error}") from error


def vulnerabilities_dir(data_root: Path, answer_set: str) -> Path:
    return data_root / answer_set / "vulnerabilities"


def load_vulnerability_cases(data_root: Path, answer_set: str) -> list[VulnerabilityCase]:
    if answer_set not in ANSWER_SETS:
        raise AnswerFormatError(f"unknown set {answer_set!r}; use one of {', '.join(ANSWER_SETS)}")
    paths = sorted(vulnerabilities_dir(data_root, answer_set).glob("*.json"))
    return [load_vulnerability_case(path) for path in paths if path.name != PROVENANCE]
