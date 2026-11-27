import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from benchmarks.audit.facts import AuditRun, AuditRunError

ASSIGNMENT_FILE = "assignment.json"


class Pair(BaseModel):
    model_config = ConfigDict(extra="ignore")

    a: str
    b: str


class MatcherAnswer(BaseModel):
    """What the blind matcher answers: the notes it paired across list A and list B, and the notes
    it left alone in each list."""

    model_config = ConfigDict(extra="ignore")

    pairs: list[Pair]
    unpaired_a: list[str]
    unpaired_b: list[str]


@dataclass(frozen=True, slots=True)
class Matching:
    """The matcher's answer from the side of one run: how many of the reference leads a record of
    the run was paired with, how many leads there are, and how many records match no lead."""

    leads_matched: int
    leads: int
    records_unmatched: int


def read_matching(answer_file: Path, run: AuditRun) -> Matching:
    """The matching an answer file holds. The file beside it, assignment.json, says which list
    is the reference. The answer must list every needs_validation record of the run."""
    answer = _answer(answer_file)
    reference = _reference(answer_file.parent / ASSIGNMENT_FILE)
    named = [
        *(pair.a for pair in answer.pairs),
        *(pair.b for pair in answer.pairs),
        *answer.unpaired_a,
        *answer.unpaired_b,
    ]
    twice = sorted({note for note in named if named.count(note) > 1})
    if twice:
        raise AuditRunError(f"the answer names note {twice[0]} more than once")
    matched = len(answer.pairs)
    if reference == "A":
        leads, records = matched + len(answer.unpaired_a), matched + len(answer.unpaired_b)
        unmatched = len(answer.unpaired_b)
    else:
        leads, records = matched + len(answer.unpaired_b), matched + len(answer.unpaired_a)
        unmatched = len(answer.unpaired_a)
    expected = None if run.records is None else run.records.needs_validation
    if records != expected:
        raise AuditRunError(
            f"the answer lists {records} records of this run, and run {run.run_id} has "
            f"{'no result' if expected is None else expected} needs_validation records"
        )
    return Matching(leads_matched=matched, leads=leads, records_unmatched=unmatched)


def _answer(path: Path) -> MatcherAnswer:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise AuditRunError(f"cannot read {path}: {error.strerror}") from error
    start, end = text.find("{"), text.rfind("}")
    try:
        return MatcherAnswer.model_validate_json(text[start : end + 1])
    except ValidationError as error:
        raise AuditRunError(f"{path} holds no JSON object that is a matcher answer") from error


def _reference(path: Path) -> str:
    try:
        assigned = json.loads(path.read_text(encoding="utf-8"))["reference"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise AuditRunError(f"{path} does not say which list is the reference") from error
    if assigned not in ("A", "B"):
        raise AuditRunError(f"{path} does not say which list is the reference")
    return str(assigned)
