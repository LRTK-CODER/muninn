import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from benchmarks.audit.facts import AuditRunError
from benchmarks.audit.match_inputs import notes

ASSIGNMENT_FILE = "assignment.json"
LETTERS = ("A", "B")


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


def read_matching(answer_file: Path, run_findings: Path, run_id: str) -> Matching:
    """The matching an answer file holds. The file beside it, assignment.json, names the findings
    file of each list and says which list is the reference. The answer must name every note of
    both lists once, and the list on the side of the run must be the notes of `run_findings`."""
    answer = _answer(answer_file)
    assignment = _assignment(answer_file.parent / ASSIGNMENT_FILE)
    ids = {letter: _ids(assignment.paths[letter], letter) for letter in LETTERS}
    side = "B" if assignment.reference == "A" else "A"
    if notes(run_findings, side) != notes(assignment.paths[side], side):
        raise AuditRunError(
            f"the answer was made for other records than the findings.json of run {run_id}: "
            f"list {side} is {assignment.paths[side]}"
        )
    named = {
        "A": [*(pair.a for pair in answer.pairs), *answer.unpaired_a],
        "B": [*(pair.b for pair in answer.pairs), *answer.unpaired_b],
    }
    every = [*named["A"], *named["B"]]
    twice = sorted({note for note in every if every.count(note) > 1})
    if twice:
        raise AuditRunError(f"the answer names note {twice[0]} more than once")
    for letter in LETTERS:
        extra = next((note for note in named[letter] if note not in ids[letter]), None)
        if extra is not None:
            raise AuditRunError(f"the answer names note {extra}, which list {letter} does not have")
        left_out = next((note for note in ids[letter] if note not in named[letter]), None)
        if left_out is not None:
            raise AuditRunError(f"the answer does not name note {left_out}")
    matched = len(answer.pairs)
    unmatched = {"A": len(answer.unpaired_a), "B": len(answer.unpaired_b)}
    leads = matched + unmatched[assignment.reference]
    return Matching(leads_matched=matched, leads=leads, records_unmatched=unmatched[side])


def _ids(path: Path, letter: str) -> list[str]:
    return [note["id"] for note in notes(path, letter)]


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


@dataclass(frozen=True, slots=True)
class Assignment:
    reference: str
    paths: dict[str, Path]


def _assignment(path: Path) -> Assignment:
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
        reference = content["reference"]
        paths = {letter: Path(content[letter]) for letter in LETTERS}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise AuditRunError(
            f"{path} does not name the findings file of each list and the reference list"
        ) from error
    if reference not in LETTERS:
        raise AuditRunError(
            f"{path} does not name the findings file of each list and the reference list"
        )
    return Assignment(reference, paths)
