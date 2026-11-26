import json
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from langchain_core.tools import BaseTool

from muninn.core.audit import ScriptRun, fingerprint_problems
from muninn.core.errors import ToolUnavailableError
from muninn.core.ledger import (
    SHOWN_ID_CHARACTERS,
    HandleTable,
    NewUnit,
    Record,
    Unit,
    largest_wave,
    new_unit,
    overview,
    reassigned,
    record_problems,
    shown,
    with_fields,
    with_record,
    with_units,
    without_record,
)
from muninn.core.results import plural
from muninn.flow.audit_check import FINDINGS_FILE, LEDGER_FILE
from muninn.flow.audit_tools import OUTPUT
from muninn.flow.folders import Folders, reply_tool
from muninn.flow.ports import SkillScripts

LEDGER_PATH = f"{OUTPUT}/{LEDGER_FILE}"
FINDINGS_PATH = f"{OUTPUT}/{FINDINGS_FILE}"
MAX_VALIDATOR_CHARACTERS = 6000
MAX_ADDED_LINES = 40
ADDED_LABEL_CHARACTERS = 60

_KEPT = (
    f"muninn keeps {LEDGER_FILE} and {FINDINGS_FILE} in this audit, so write_file and edit_file "
    "do not change them. Read them with read_file or ledger_overview. Change the ledger with "
    "add_units, update_unit and reassign_unit, and the records with put_record and "
    "remove_record. Each of them saves only what the skill's validator accepts."
)
KEPT_FILES = {LEDGER_PATH: _KEPT, FINDINGS_PATH: _KEPT}


@dataclass(frozen=True, slots=True)
class _Change:
    units: list[Unit]
    table: HandleTable
    reply: str


class LedgerTools:
    """The tools that change coverage-ledger.json and findings.json for the main agent, in an
    audit whose files muninn keeps.

    Each change reads the file, changes it, sorts it and runs the skill's validator on the result
    before it saves anything, all under the lock of `folders`. A change that the validator
    refuses is refused with the validator's text, and the file is as it was. A validator that
    cannot run raises ToolUnavailableError, which ends the node. The handles of the units are
    kept in `handles`, a file outside the output folder.
    """

    def __init__(
        self, folders: Folders, output: Path, scripts: SkillScripts, handles: Path
    ) -> None:
        self._folders = folders
        self._output = output
        self._scripts = scripts
        self._handles = handles

    def start(self) -> None:
        """Make findings.json hold no records when it is not there, so that an audit with no
        candidate has the file the output check needs."""
        if not (self._output / FINDINGS_FILE).exists():
            self._folders.rewrite_file(FINDINGS_PATH, lambda _: _dump([]), create=True)

    def ledger_overview(self) -> str:
        units = self._units(self._read(LEDGER_FILE))
        records = self._records(self._read(FINDINGS_FILE))
        return overview(units, records, self._table().with_units(units))

    def add_units(self, units: list[NewUnit]) -> str:
        if not units:
            raise ValueError("give at least one unit")

        def make(old: list[Unit], table: HandleTable) -> _Change:
            wave = largest_wave(old)
            made = [
                new_unit(
                    spec, self._coverage_id(number, spec), wave if spec.wave is None else spec.wave
                )
                for number, spec in enumerate(units, 1)
            ]
            added = with_units(old, made)
            table = table.with_ids(unit["coverage_id"] for unit in made)
            lines = [
                f"{table.handle(unit['coverage_id'])} "
                f"{shown(unit['surface'], ADDED_LABEL_CHARACTERS)}"
                for unit in made[:MAX_ADDED_LINES]
            ]
            if len(made) > MAX_ADDED_LINES:
                lines.append(f"and {len(made) - MAX_ADDED_LINES} more")
            head = f"added {plural(len(made), 'unit')}; the ledger has {plural(len(added), 'unit')}"
            return _Change(added, table, "\n".join([head, *lines]))

        return self._change_ledger(make)

    def update_unit(self, unit: str, fields: dict[str, Any]) -> str:
        def make(old: list[Unit], table: HandleTable) -> _Change:
            coverage_id, handle = self._named(unit, old, table)
            changed = with_fields(_one(old, coverage_id), fields, self._derived_coverage_id)
            known = {entry["coverage_id"] for entry in old if entry["coverage_id"] != coverage_id}
            if changed["coverage_id"] in known:
                taken = shown(changed["coverage_id"], SHOWN_ID_CHARACTERS)
                raise ValueError(
                    f"a unit with coverage_id {taken!r} is already in the ledger; those "
                    "canonical_refs belong to another unit"
                )
            now = [changed if entry["coverage_id"] == coverage_id else entry for entry in old]
            table = table.renamed(coverage_id, changed["coverage_id"])
            names = ", ".join(sorted(fields))
            reply = f"updated {handle} ({names}); it is now {changed.get('status')}"
            return _Change(now, table, reply)

        return self._change_ledger(make)

    def reassign_unit(self, unit: str, reason: str) -> str:
        def make(old: list[Unit], table: HandleTable) -> _Change:
            coverage_id, handle = self._named(unit, old, table)
            again = reassigned(_one(old, coverage_id), reason)
            now = [again if entry["coverage_id"] == coverage_id else entry for entry in old]
            reply = (
                f"reassigned {handle}: its evidence is archived in attempts, and it is planned "
                f"again in wave {again['wave']} with no owner"
            )
            return _Change(now, table, reply)

        return self._change_ledger(make)

    def put_record(self, record: dict[str, Any]) -> str:
        def make(old: list[Record]) -> tuple[list[Record], str]:
            problems = record_problems(record, self._units(self._read(LEDGER_FILE)))
            if problems:
                raise ValueError("\n".join(problems))
            now = with_record(old, record)
            reply = (
                f"saved the {record.get('verdict')} record {record['fingerprint']}; "
                f"{FINDINGS_FILE} has {plural(len(now), 'record')}"
            )
            return now, reply

        return self._change_records(make)

    def remove_record(self, fingerprint: str) -> str:
        def make(old: list[Record]) -> tuple[list[Record], str]:
            now = without_record(old, fingerprint)
            left = plural(len(now), "record")
            return now, f"removed the record {fingerprint}; {FINDINGS_FILE} has {left}"

        return self._change_records(make)

    def tools(self) -> list[BaseTool]:
        return [
            reply_tool(
                self.ledger_overview,
                f"List every unit of {LEDGER_PATH} on one line, with its handle (u1, u2, ...), "
                f"status, owner, wave, fingerprints, number of checks and unresolved facts, and "
                f"every record of {FINDINGS_PATH} on one line. Use it instead of reading the "
                "files.",
            ),
            reply_tool(
                self.add_units,
                f"Add units to {LEDGER_PATH}, or make it when it is not there. For each unit "
                "give canonical_refs, the human surface, boundary, subsystem and attack_class, "
                "and starting_paths. muninn makes the coverage_id, fills the evidence fields "
                "empty, and sorts. A unit is planned unless you give another status with its "
                "reason in unresolved. Returns the handle of each new unit.",
            ),
            reply_tool(
                self.update_unit,
                f"Replace the given fields of one unit of {LEDGER_PATH}. unit is its handle "
                "(u1) or its coverage_id. fields is an object of field names and their new "
                "values, for example status, agent_id, reviewed_paths, local_checks, "
                "result_fingerprints and unresolved. coverage_id and attempts cannot change. "
                "canonical_refs can change only for a unit with no evidence and no attempts; "
                "muninn then makes the new coverage_id and the unit keeps its handle. The ledger "
                "is saved only when the skill's validator accepts it.",
            ),
            reply_tool(
                self.reassign_unit,
                "Plan a covered, candidate or blocked unit again: its evidence moves to attempts "
                "with the reason, its wave goes up by 1, and it is planned with no owner. unit is "
                "its handle (u1) or its coverage_id.",
            ),
            reply_tool(
                self.put_record,
                f"Add one record to {FINDINGS_PATH}, or replace the record with the same "
                "fingerprint, keeping the records in fingerprint order. The record must be one "
                "the skill's validator accepts, not confirmed, and its fingerprint must be listed "
                "in result_fingerprints of a unit, in its current state or an archived attempt.",
            ),
            reply_tool(
                self.remove_record,
                f"Delete the record with this fingerprint from {FINDINGS_PATH}.",
            ),
        ]

    def _derived_coverage_id(self, refs: dict[str, str]) -> str:
        try:
            return self._scripts.coverage_id(refs)
        except ValueError as error:
            raise ValueError(f"canonical_refs: {error}") from error

    def _coverage_id(self, number: int, spec: NewUnit) -> str:
        try:
            return self._scripts.coverage_id(spec.canonical_refs.model_dump(exclude_none=True))
        except ValueError as error:
            raise ValueError(f"unit {number} of this call: {error}") from error

    def _named(self, name: str, units: list[Unit], table: HandleTable) -> tuple[str, str]:
        if not units:
            raise ValueError(f"there is no coverage unit yet; add_units makes {LEDGER_FILE}")
        coverage_id = table.resolve(name, units)
        return coverage_id, table.handle(coverage_id) or "?"

    def _change_ledger(self, make: Callable[[list[Unit], HandleTable], _Change]) -> str:
        reply = ""

        def transform(text: str) -> str:
            nonlocal reply
            units = self._units(text)
            before = self._table()
            change = make(units, before.with_units(units))
            kept = sorted(change.units, key=lambda unit: str(unit["coverage_id"]))
            made = _dump(kept)
            self._validate(LEDGER_FILE, made, self._scripts.validate_coverage_ledger)
            records = self._peer(FINDINGS_FILE)
            if records is not None:
                problems = fingerprint_problems(records, kept, complete=False)
                if problems:
                    raise ValueError(
                        "\n".join(problems)
                        + "\nRemove the record with remove_record, or keep its fingerprint in a "
                        "unit."
                    )
            if change.table != before:
                self._save_table(change.table)
            reply = change.reply
            return made

        self._folders.rewrite_file(LEDGER_PATH, transform, create=True)
        return reply

    def _change_records(self, make: Callable[[list[Record]], tuple[list[Record], str]]) -> str:
        reply = ""

        def transform(text: str) -> str:
            nonlocal reply
            records, reply = make(self._records(text))
            made = _dump(records)
            self._validate(FINDINGS_FILE, made, self._scripts.validate_findings)
            return made

        self._folders.rewrite_file(FINDINGS_PATH, transform, create=True)
        return reply

    def _validate(self, name: str, text: str, validate: Callable[[Path], ScriptRun]) -> None:
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError(f"the new {name} holds text that cannot be written as UTF-8") from None
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / name
            path.write_text(text, encoding="utf-8", newline="")
            run = validate(path)
        if run.did_not_run:
            raise ToolUnavailableError(run.output.strip())
        if not run.passed:
            output = run.output.strip()
            if len(output) > MAX_VALIDATOR_CHARACTERS:
                left = len(output) - MAX_VALIDATOR_CHARACTERS
                output = f"{output[:MAX_VALIDATOR_CHARACTERS]}\n[{left} more characters left out]"
            raise ValueError(
                f"nothing was saved: the new {name} does not pass the skill's validator "
                f"(exit code {run.exit_code}):\n{output}"
            )

    def _read(self, name: str) -> str:
        path = self._output / name
        if not path.is_file() or path.is_symlink():
            return ""
        return path.read_text(encoding="utf-8", newline="")

    def _peer(self, name: str) -> list[Any] | None:
        try:
            parsed = json.loads(self._read(name) or "[]")
        except ValueError:
            return None
        return parsed if isinstance(parsed, list) else None

    def _units(self, text: str) -> list[Unit]:
        parsed = _parse(text, LEDGER_FILE)
        if not all(
            isinstance(unit, dict) and isinstance(unit.get("coverage_id"), str) for unit in parsed
        ):
            raise ValueError(f"{LEDGER_FILE} holds an entry that is not a unit with a coverage_id")
        return parsed

    def _records(self, text: str) -> list[Record]:
        parsed = _parse(text, FINDINGS_FILE)
        if not all(isinstance(record, dict) for record in parsed):
            raise ValueError(f"{FINDINGS_FILE} holds an entry that is not an object")
        return parsed

    def _table(self) -> HandleTable:
        if not self._handles.is_file():
            return HandleTable()
        try:
            data = json.loads(self._handles.read_text(encoding="utf-8"))
        except ValueError:
            data = None
        return HandleTable.from_json(data)

    def _save_table(self, table: HandleTable) -> None:
        self._handles.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._handles.with_name(f".muninn-write-{uuid4().hex}.tmp")
        try:
            temporary.write_text(json.dumps(table.to_json()), encoding="utf-8")
            temporary.replace(self._handles)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise


def _parse(text: str, name: str) -> list[Any]:
    if not text.strip():
        return []
    try:
        parsed = json.loads(text)
    except ValueError as error:
        raise ValueError(
            f"{name} is not valid JSON, so muninn cannot change it ({error})"
        ) from error
    if not isinstance(parsed, list):
        raise ValueError(  # noqa: TRY004
            f"{name} is not a JSON array, so muninn cannot change it"
        )
    return parsed


def _dump(entries: list[Any]) -> str:
    return json.dumps(entries, indent=2, ensure_ascii=False)


def _one(units: list[Unit], coverage_id: str) -> Unit:
    return next(unit for unit in units if unit["coverage_id"] == coverage_id)
