import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from benchmarks.audit.facts import AuditRun, AuditRunError, read_audit_run
from benchmarks.audit.match_inputs import coin, findings_file, write_match_inputs
from benchmarks.audit.matching import Matching, read_matching
from benchmarks.audit.table import render_tables
from muninn.adapters.paths import muninn_home
from muninn.adapters.run_store import LocalRunStore


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    try:
        store = LocalRunStore(muninn_home())
        if arguments.command == "table":
            sys.stdout.write(_table(store, arguments.runs, arguments.match))
        elif arguments.command == "facts":
            run = read_audit_run(store, arguments.run)
            sys.stdout.write(json.dumps(asdict(run), indent=2) + "\n")
        else:
            _match_inputs(store, arguments.reference, arguments.run, arguments.out)
    except AuditRunError as error:
        sys.stderr.write(f"error: {error}\n")
        return 1
    return 0


def _table(store: LocalRunStore, run_ids: list[str], match: list[str]) -> str:
    runs = [read_audit_run(store, run_id) for run_id in run_ids]
    return render_tables(runs, _matches(store, runs, match))


def _matches(store: LocalRunStore, runs: list[AuditRun], given: list[str]) -> dict[str, Matching]:
    by_id = {run.run_id: run for run in runs}
    matches: dict[str, Matching] = {}
    for item in given:
        run_id, separator, answer = item.partition("=")
        if not separator or not answer:
            raise AuditRunError(f"--match takes <run-id>=<answer file>, not {item!r}")
        if run_id not in by_id:
            raise AuditRunError(f"--match names run {run_id}, which is not in the table")
        matches[run_id] = read_matching(Path(answer), _run_findings(store, run_id), run_id)
    return matches


def _run_findings(store: LocalRunStore, run_id: str) -> Path:
    run = read_audit_run(store, run_id)
    node = next(n.node_id for n in store.list_node_runs(run.run_id) if n.kind == "audit")
    return findings_file(store.node_output(run_id, node), run_id)


def _match_inputs(store: LocalRunStore, reference: Path, run_id: str, out: Path) -> None:
    findings = _run_findings(store, run_id)
    a, b, characters = write_match_inputs(reference, findings, out, reference_is_a=coin())
    sys.stdout.write(f"list A: {a} notes, list B: {b} notes, prompt: {characters:,} characters\n")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m benchmarks.audit")
    commands = parser.add_subparsers(dest="command", required=True)
    table = commands.add_parser("table", help="print the tables of a result comment")
    table.add_argument("runs", nargs="+", metavar="run-id")
    table.add_argument(
        "--match",
        action="append",
        default=[],
        metavar="RUN=ANSWER",
        help="fill the matcher rows of a run from the matcher's answer file",
    )
    facts = commands.add_parser("facts", help="print the record of a run as JSON")
    facts.add_argument("run", metavar="run-id")
    inputs = commands.add_parser("match-inputs", help="write the two lists a blind matcher gets")
    inputs.add_argument("reference", type=Path, help="findings.json of the reference")
    inputs.add_argument("run", metavar="run-id")
    inputs.add_argument("out", type=Path, help="folder for prompt.txt and assignment.json")
    return parser
