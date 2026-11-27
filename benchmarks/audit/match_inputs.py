import json
import random
from pathlib import Path
from typing import Any

from benchmarks.audit.facts import FINDINGS_FILE, AuditRunError

PROMPT = """\
Below are two lists of notes from security reviews of the same web application. Each note has \
a title, a description and a trace of code locations.

Pair notes across the two lists. A note in list A and a note in list B form a pair only when \
both are about the same route of the application (the same HTTP method and path) and the same \
kind of flaw. A note belongs to at most one pair.

Do not judge whether a note is right. Use nothing but the text of the notes.

Answer with JSON only, in this shape:
{"pairs": [{"a": "A3", "b": "B1", "reason": "one line"}], "unpaired_a": ["A1"], \
"unpaired_b": ["B2"]}
"""


def notes(path: Path, letter: str) -> list[dict[str, Any]]:
    """The needs_validation records of a findings file with their titles, descriptions and traces
    only, numbered from 1 behind the letter of their list."""
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise AuditRunError(f"cannot read the findings in {path}") from error
    if isinstance(records, dict):
        records = records.get("findings")
    if not isinstance(records, list):
        raise AuditRunError(
            f"the findings in {path} is not a list of records or an object with a findings list"
        )
    if not all(isinstance(record, dict) for record in records):
        raise AuditRunError(f"the findings in {path} has an entry that is not an object")
    kept = [record for record in records if record.get("verdict") == "needs_validation"]
    return [
        {
            "id": f"{letter}{number}",
            "title": record.get("title"),
            "description": record.get("description"),
            "trace": [
                {key: step.get(key) for key in ("kind", "file", "line", "scope", "description")}
                for step in record.get("trace", [])
            ],
        }
        for number, record in enumerate(kept, start=1)
    ]


def coin() -> bool:
    return random.SystemRandom().random() < 0.5


def write_match_inputs(
    reference: Path, findings: Path, out: Path, *, reference_is_a: bool
) -> tuple[int, int, int]:
    """Write the matcher's prompt and the assignment of the lists to `out`. Returns the number of
    notes in list A, in list B, and the characters of the prompt."""
    first, second = (reference, findings) if reference_is_a else (findings, reference)
    list_a, list_b = notes(first, "A"), notes(second, "B")
    out.mkdir(parents=True, exist_ok=True)
    assignment = {"A": str(first), "B": str(second), "reference": "A" if reference_is_a else "B"}
    (out / "assignment.json").write_text(json.dumps(assignment, indent=2), encoding="utf-8")
    prompt = (
        PROMPT
        + "\nLIST A\n"
        + json.dumps(list_a, indent=1, ensure_ascii=False)
        + "\n\nLIST B\n"
        + json.dumps(list_b, indent=1, ensure_ascii=False)
        + "\n"
    )
    (out / "prompt.txt").write_text(prompt, encoding="utf-8")
    return len(list_a), len(list_b), len(prompt)


def findings_file(output: Path | None, run_id: str) -> Path:
    path = None if output is None else output / FINDINGS_FILE
    if path is None or not path.is_file():
        raise AuditRunError(f"run {run_id} has no {FINDINGS_FILE} in its output folder")
    return path
