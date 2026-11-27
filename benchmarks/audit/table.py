from collections.abc import Callable, Mapping, Sequence

from benchmarks.audit.facts import AuditRun, VerifierUse
from benchmarks.audit.matching import Matching

NOT_AVAILABLE = "n/a"


def minutes_text(seconds: float) -> str:
    return f"{seconds / 60:.1f}"


def render_tables(runs: Sequence[AuditRun], matches: Mapping[str, Matching]) -> str:
    """The two tables of a result comment, one column for each run. The rows that need a matcher's
    answer are in the first table when any run has one."""
    matched = bool(matches)

    def of_match(read: Callable[[Matching], str]) -> Callable[[AuditRun], str]:
        return lambda run: NOT_AVAILABLE if run.run_id not in matches else read(matches[run.run_id])

    rows: list[tuple[str, Callable[[AuditRun], str]]] = [
        ("run", lambda run: f"`{run.run_id}`"),
        ("time", lambda run: f"{minutes_text(run.seconds)} min"),
    ]
    if matched:
        rows.append(("leads matched", of_match(lambda m: f"{m.leads_matched} of {m.leads}")))
    rows.append(("`needs_validation` records", lambda run: _count(_needs_validation(run))))
    if matched:
        rows.append(("records that match no lead", of_match(lambda m: str(m.records_unmatched))))
    rows += [
        ("model calls of the main agent", lambda run: str(run.model_calls)),
        ("sub-agents", lambda run: str(run.subagents)),
        ("cost", lambda run: run.cost),
        ("units deferred for the limit", lambda run: _count(run.deferred_units)),
        ("end", lambda run: f"`{run.end}`" if run.end else "no result"),
        ("reason", lambda run: " ".join(run.reason.split()) if run.reason else "none"),
    ]
    verifier_rows: list[tuple[str, Callable[[AuditRun], str]]] = [
        ("candidate validation", lambda run: _verifiers(run.candidate_verifiers)),
        ("record verification", lambda run: _verifiers(run.record_verifiers)),
    ]
    return _table(runs, rows) + "\n" + _table(runs, verifier_rows)


def _table(runs: Sequence[AuditRun], rows: Sequence[tuple[str, Callable[[AuditRun], str]]]) -> str:
    lines = [
        "| | " + " | ".join(_cell(run.project) for run in runs) + " |",
        "|---" * (len(runs) + 1) + "|",
    ]
    lines += [
        f"| {_cell(name)} | " + " | ".join(_cell(cell(run)) for run in runs) + " |"
        for name, cell in rows
    ]
    return "\n".join(lines) + "\n"


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def _needs_validation(run: AuditRun) -> int | None:
    return None if run.records is None else run.records.needs_validation


def _count(value: int | None) -> str:
    return NOT_AVAILABLE if value is None else str(value)


def _verifiers(use: VerifierUse | None) -> str:
    if use is None:
        return "none"
    noun = "verifier" if use.verifiers == 1 else "verifiers"
    if use.seconds is None:
        return f"{use.verifiers} {noun}, none finished"
    return f"{use.verifiers} {noun} in {minutes_text(use.seconds)} min"
