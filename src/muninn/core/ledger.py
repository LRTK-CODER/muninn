import copy
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from muninn.core.audit import confirmed_problems, fingerprint_problems
from muninn.core.results import plural

type Unit = dict[str, Any]
type Record = dict[str, Any]

REASSIGNABLE = ("covered", "candidate", "blocked")
UNASSIGNED = ("planned", "deferred", "out_of_scope", "not_applicable")
ATTEMPT_FIELDS = (
    "wave",
    "status",
    "agent_id",
    "reviewed_paths",
    "local_checks",
    "result_fingerprints",
    "unresolved",
)
EVIDENCE_FIELDS = ("reviewed_paths", "local_checks", "result_fingerprints", "unresolved")
UNIT_LABEL_CHARACTERS = 40
RECORD_TITLE_CHARACTERS = 60
SHOWN_FINGERPRINTS = 3
SHOWN_ID_CHARACTERS = 100
_HANDLE = re.compile(r"u[1-9][0-9]*")


@dataclass(frozen=True, slots=True)
class Candidate:
    """What muninn remembers of a hunter's candidate: its title, the verdict the hunter proposed,
    and the hunter. The whole candidate is in the hunter's kept reply."""

    title: str
    proposed_verdict: str
    agent_id: str


class CanonicalRefs(BaseModel):
    """The four references that make the coverage ID of a unit, and the lifecycle when the unit
    uses one."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    surface: str = Field(description="A path plus the entrypoint, such as src/app.py#POST /users.")
    boundary: str = Field(description="A path plus the check that guards the surface.")
    subsystem: str
    attack_class: str = Field(description="The skill's attack-class file and heading.")
    lifecycle: str | None = None


class ExcludedBlock(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    block: str
    reason: str


class NewUnit(BaseModel):
    """A unit that is not hunted yet. muninn gives it the coverage ID and the empty fields of a
    unit with no evidence."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    canonical_refs: CanonicalRefs
    surface: str = Field(description="The surface in words a reader understands.")
    boundary: str = Field(description="The boundary in words a reader understands.")
    subsystem: str
    attack_class: str
    lifecycle: str | None = Field(
        default=None,
        description="Only with canonical_refs.lifecycle: the lifecycle in words. Both or neither.",
    )
    starting_paths: list[str] = Field(description="Repo-relative paths where a hunter starts.")
    ordinary_attack_class_block: str | None = None
    selected_companion_blocks: list[str] = Field(default_factory=list)
    excluded_blocks: list[ExcludedBlock] = Field(default_factory=list)
    prior_status: str = Field(default="none", description="The skill's prior_status value.")
    status: Literal["planned", "deferred", "out_of_scope", "not_applicable"] = Field(
        default="planned",
        description="planned unless the unit is not hunted. Then give the reason in unresolved.",
    )
    unresolved: list[str] = Field(
        default_factory=list, description="The reason, for a unit that is not planned."
    )
    wave: int | None = Field(
        default=None, description="Leave it out for the largest wave in the ledger, or 1."
    )

    @model_validator(mode="after")
    def _lifecycle_in_both(self) -> Self:
        if (self.lifecycle is None) != (self.canonical_refs.lifecycle is None):
            raise ValueError("lifecycle and canonical_refs.lifecycle must be given together")
        return self


def shown(text: str, limit: int) -> str:
    """The text on one line, cut at `limit` characters."""
    line = " ".join(text.split())
    return line if len(line) <= limit else f"{line[: limit - 3]}..."


def new_unit(spec: NewUnit, coverage_id: str, wave: int) -> Unit:
    unit: Unit = {
        "coverage_id": coverage_id,
        "canonical_refs": spec.canonical_refs.model_dump(exclude_none=True),
        "surface": spec.surface,
        "boundary": spec.boundary,
        "subsystem": spec.subsystem,
        "attack_class": spec.attack_class,
    }
    if spec.lifecycle is not None:
        unit["lifecycle"] = spec.lifecycle
    unit.update(
        starting_paths=list(spec.starting_paths),
        ordinary_attack_class_block=spec.ordinary_attack_class_block,
        selected_companion_blocks=list(spec.selected_companion_blocks),
        excluded_blocks=[block.model_dump() for block in spec.excluded_blocks],
        prior_status=spec.prior_status,
        attempts=[],
        wave=wave,
        status=spec.status,
        agent_id=None,
        reviewed_paths=[],
        local_checks=[],
        result_fingerprints=[],
        unresolved=list(spec.unresolved),
    )
    return unit


def largest_wave(units: Sequence[Unit]) -> int:
    waves = [
        int(wave)
        for unit in units
        if isinstance(wave := unit.get("wave"), int | float) and wave == int(wave)
    ]
    return max(waves, default=1)


def with_units(units: Sequence[Unit], new: Sequence[Unit]) -> list[Unit]:
    """The units and the new ones, sorted by coverage ID. A coverage ID that is already there, or
    given twice, is refused."""
    seen = {unit["coverage_id"] for unit in units}
    for unit in new:
        coverage_id = unit["coverage_id"]
        if coverage_id in seen:
            known = coverage_id in {old["coverage_id"] for old in units}
            raise ValueError(
                f"a unit with coverage_id {shown(coverage_id, SHOWN_ID_CHARACTERS)!r} "
                + (
                    "is already in the ledger; change it with update_unit"
                    if known
                    else "is given twice in this call"
                )
            )
        seen.add(coverage_id)
    return sorted([*units, *new], key=_coverage_id)


def with_fields(
    unit: Unit,
    fields: Mapping[str, Any],
    coverage_id_of: Callable[[dict[str, str]], str] | None = None,
) -> Unit:
    """The unit with the given fields replaced. Its coverage_id cannot change, and archived attempts
    are only added to by `reassigned`. canonical_refs can change while the unit has no evidence and
    no attempts, when `coverage_id_of` derives the new coverage_id from them."""
    if not fields:
        raise ValueError("there are no fields to change; give at least one")
    if "coverage_id" in fields:
        raise ValueError(
            "coverage_id names the unit and cannot be given; change canonical_refs of a unit with "
            "no result, or add a new unit with add_units instead"
        )
    if "attempts" in fields:
        raise ValueError(
            "attempts is append-only and cannot be changed; reassign_unit archives a result there"
        )
    changed = {**unit, **copy.deepcopy(dict(fields))}
    if "canonical_refs" in fields:
        if coverage_id_of is None or not _has_no_result(unit):
            raise ValueError(
                "canonical_refs names the unit and can be changed only while its status is one of "
                f"{', '.join(UNASSIGNED)} and it has no evidence and no attempts; add a new unit "
                "with add_units instead"
            )
        refs = CanonicalRefs.model_validate(fields["canonical_refs"]).model_dump(exclude_none=True)
        changed["canonical_refs"] = refs
        changed["coverage_id"] = coverage_id_of(refs)
    return changed


def _has_no_result(unit: Unit) -> bool:
    return (
        unit.get("status") in UNASSIGNED
        and not unit.get("attempts")
        and not any(unit.get(name) for name in EVIDENCE_FIELDS if name != "unresolved")
    )


def reassigned(unit: Unit, reason: str) -> Unit:
    """The unit planned again for its next wave, with the evidence of this wave archived in
    `attempts` under the reason."""
    status = unit.get("status")
    if status not in REASSIGNABLE:
        raise ValueError(
            f"the unit has status {status}; only a unit that is covered, candidate or blocked "
            "has a result to archive"
        )
    attempt = {name: copy.deepcopy(unit.get(name)) for name in ATTEMPT_FIELDS}
    attempt["reassignment_reason"] = reason
    wave = unit["wave"]
    again = {name: copy.deepcopy(value) for name, value in unit.items()}
    again["attempts"] = [*unit.get("attempts", []), attempt]
    again["wave"] = wave + 1
    again["status"] = "planned"
    again["agent_id"] = None
    for name in EVIDENCE_FIELDS:
        again[name] = []
    return again


def with_record(records: Sequence[Record], record: Record) -> list[Record]:
    """The records with this one added, or replacing the one with its fingerprint, in fingerprint
    order."""
    fingerprint = record["fingerprint"]
    kept = [old for old in records if old.get("fingerprint") != fingerprint]
    return sorted([*kept, record], key=_fingerprint)


def without_record(records: Sequence[Record], fingerprint: str) -> list[Record]:
    kept = [record for record in records if record.get("fingerprint") != fingerprint]
    if len(kept) == len(records):
        raise ValueError(
            "findings.json has no record with fingerprint "
            f"{shown(fingerprint, SHOWN_ID_CHARACTERS)!r}"
        )
    return kept


def record_problems(record: Record, units: Sequence[Unit]) -> list[str]:
    """Why a record cannot go into findings.json: it has no fingerprint, it is confirmed (muninn
    runs no target code), or no unit lists its fingerprint, live or archived."""
    fingerprint = record.get("fingerprint")
    if not isinstance(fingerprint, str) or not fingerprint:
        return ["the record has no fingerprint; every record needs one"]
    return [
        *confirmed_problems([record]),
        *fingerprint_problems([record], list(units), complete=False),
    ]


@dataclass(frozen=True, slots=True)
class HandleTable:
    """The coverage IDs of an audit's units in the order they got a handle. The handle `u3` is the
    third one, for good: a unit that leaves the ledger keeps its place."""

    ids: tuple[str, ...] = ()

    def number(self, coverage_id: str) -> int:
        """The number of the handle, or past the last one for a unit that has none."""
        try:
            return self.ids.index(coverage_id) + 1
        except ValueError:
            return len(self.ids) + 1

    def handle(self, coverage_id: str) -> str | None:
        return f"u{self.number(coverage_id)}" if coverage_id in self.ids else None

    def with_ids(self, coverage_ids: Iterable[str]) -> Self:
        """The table with each coverage ID that has no handle yet added, in the order given."""
        known = set(self.ids)
        added = [
            coverage_id for coverage_id in dict.fromkeys(coverage_ids) if coverage_id not in known
        ]
        return self if not added else type(self)((*self.ids, *added))

    def renamed(self, old: str, new: str) -> Self:
        """The table with the handle of `old` kept for `new`."""
        return type(self)(
            tuple(new if coverage_id == old else coverage_id for coverage_id in self.ids)
        )

    def with_units(self, units: Sequence[Unit]) -> Self:
        """The table with a handle for each unit that has none, in coverage ID order."""
        return self.with_ids(sorted(unit["coverage_id"] for unit in units))

    def resolve(self, name: str, units: Sequence[Unit]) -> str:
        """The coverage ID of the unit a handle or a coverage ID names."""
        present = {unit["coverage_id"] for unit in units}
        if _HANDLE.fullmatch(name):
            number = int(name[1:])
            if number > len(self.ids):
                raise ValueError(f"there is no unit {name}; ledger_overview lists the units")
            coverage_id = self.ids[number - 1]
            if coverage_id not in present:
                raise ValueError(
                    f"unit {name} is no longer in the ledger; ledger_overview lists the units"
                )
            return coverage_id
        if name in present:
            return name
        raise ValueError(
            f"{shown(name, SHOWN_ID_CHARACTERS)!r} is neither a handle such as u1 nor the "
            "coverage_id of a unit; ledger_overview lists the units"
        )

    def to_json(self) -> dict[str, Any]:
        return {"units": list(self.ids)}

    @classmethod
    def from_json(cls, data: object) -> Self:
        ids = data.get("units") if isinstance(data, dict) else None
        if (
            not isinstance(ids, list)
            or not all(isinstance(entry, str) for entry in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError(
                "muninn's handle table is not an object with a list of distinct coverage IDs"
            )
        return cls(tuple(ids))


def overview(
    units: Sequence[Unit],
    records: Sequence[Record],
    table: HandleTable,
    candidates: Mapping[str, Candidate] | None = None,
) -> str:
    """One line for each unit, one for each record and one for each candidate the hunters
    proposed: enough to choose the next step without reading the files."""
    lines = []
    if units:
        counts = Counter(str(unit.get("status")) for unit in units)
        states = ", ".join(f"{count} {status}" for status, count in counts.items())
        lines.append(f"coverage ledger: {plural(len(units), 'unit')} ({states})")
        by_handle = sorted(units, key=lambda unit: table.number(unit["coverage_id"]))
        lines += [_unit_line(unit, table) for unit in by_handle]
    else:
        lines.append("no coverage units yet; add_units makes coverage-ledger.json")
    if records:
        lines.append(f"records in findings.json: {len(records)}")
        lines += [_record_line(record) for record in records]
    if candidates:
        recorded = {record.get("fingerprint") for record in records}
        lines.append(f"candidates of the hunters: {len(candidates)}")
        lines += [
            _candidate_line(fingerprint, candidate, recorded=fingerprint in recorded)
            for fingerprint, candidate in sorted(candidates.items())
        ]
    return "\n".join(lines)


def _unit_line(unit: Unit, table: HandleTable) -> str:
    fingerprints = [str(entry) for entry in unit.get("result_fingerprints", [])]
    left = len(fingerprints) - SHOWN_FINGERPRINTS
    listed = ", ".join(fingerprints[:SHOWN_FINGERPRINTS]) + (f" +{left}" if left > 0 else "")
    owner = unit.get("agent_id")
    return (
        f"{table.handle(unit['coverage_id']) or '?'} {unit.get('status')} "
        f"{owner if isinstance(owner, str) else '-'} wave {unit.get('wave')} | "
        f"fp: {listed or '-'} | {plural(len(unit.get('local_checks', [])), 'check')}, "
        f"{len(unit.get('unresolved', []))} unresolved | "
        f"{shown(str(unit.get('surface')), UNIT_LABEL_CHARACTERS)} | "
        f"{shown(str(unit.get('boundary')), UNIT_LABEL_CHARACTERS)}"
    )


def _record_line(record: Record) -> str:
    return (
        f"{record.get('fingerprint')} {record.get('verdict')} | "
        f"{shown(str(record.get('title')), RECORD_TITLE_CHARACTERS)}"
    )


def _candidate_line(fingerprint: str, candidate: Candidate, *, recorded: bool) -> str:
    return (
        f"{fingerprint} {candidate.proposed_verdict} by {candidate.agent_id} | "
        f"{'recorded' if recorded else 'no record'} | "
        f"{shown(candidate.title, RECORD_TITLE_CHARACTERS)}"
    )


def _coverage_id(unit: Unit) -> str:
    return str(unit["coverage_id"])


def _fingerprint(record: Record) -> str:
    return str(record["fingerprint"])
