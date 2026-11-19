import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from benchmarks.scoring.authorization_score import AuthorizationCounts
from benchmarks.scoring.score import Counts
from benchmarks.scoring.vulnerability_score import VulnerabilityCounts
from muninn.core.models import Billing

SCHEMA = """
CREATE TABLE IF NOT EXISTS bench_scores (
    run_id TEXT NOT NULL REFERENCES runs(id), set_name TEXT NOT NULL, case_id TEXT NOT NULL,
    scored_at TEXT NOT NULL, snapshot_matches INTEGER NOT NULL,
    answers INTEGER NOT NULL, correct INTEGER NOT NULL, unknown INTEGER NOT NULL,
    false_public INTEGER NOT NULL, false_authenticated INTEGER NOT NULL,
    missing INTEGER NOT NULL, extra INTEGER NOT NULL,
    public_total INTEGER NOT NULL, public_caught INTEGER NOT NULL,
    PRIMARY KEY (run_id, set_name, case_id));
CREATE TABLE IF NOT EXISTS vulnerability_scores (
    run_id TEXT NOT NULL REFERENCES runs(id), set_name TEXT NOT NULL, case_id TEXT NOT NULL,
    scored_at TEXT NOT NULL,
    findings INTEGER NOT NULL, tp INTEGER NOT NULL,
    fp_trap INTEGER NOT NULL, fp_unlisted INTEGER NOT NULL,
    fn INTEGER NOT NULL, tn INTEGER NOT NULL, withheld INTEGER NOT NULL,
    PRIMARY KEY (run_id, set_name, case_id));
CREATE TABLE IF NOT EXISTS authorization_scores (
    run_id TEXT NOT NULL REFERENCES runs(id), set_name TEXT NOT NULL, case_id TEXT NOT NULL,
    scored_at TEXT NOT NULL, snapshot_matches INTEGER NOT NULL,
    caught INTEGER NOT NULL, missed INTEGER NOT NULL, false_alarms INTEGER NOT NULL,
    protected_kept INTEGER NOT NULL, not_listed INTEGER NOT NULL, outside INTEGER NOT NULL,
    PRIMARY KEY (run_id, set_name, case_id));
"""

COUNT_COLUMNS = (
    "answers",
    "correct",
    "unknown",
    "false_public",
    "false_authenticated",
    "missing",
    "extra",
    "public_total",
    "public_caught",
)

VULNERABILITY_COLUMNS = ("findings", "tp", "fp_trap", "fp_unlisted", "fn", "tn", "withheld")

AUTHORIZATION_COLUMNS = (
    "caught",
    "missed",
    "false_alarms",
    "protected_kept",
    "not_listed",
    "outside",
)

_RUN_FACTS = """(
    SELECT r.id AS run_id, r.flow_name, r.started_at, r.ended_at, r.note,
           CASE WHEN COUNT(n.run_id) = COUNT(n.cost_usd)
                THEN COALESCE(SUM(n.cost_usd), 0) END AS cost_usd,
           GROUP_CONCAT(DISTINCT n.billing) AS billings,
           COALESCE(SUM(n.input_tokens), 0) AS input_tokens,
           COALESCE(SUM(n.output_tokens), 0) AS output_tokens
    FROM runs r
    LEFT JOIN node_runs n ON n.run_id = r.id
    GROUP BY r.id)"""

_RUN_COLUMNS = (
    "f.flow_name, f.started_at, f.ended_at, f.note, f.cost_usd, f.billings, "
    "f.input_tokens, f.output_tokens"
)

_HISTORY = (
    """
SELECT s.run_id, s.set_name, s.case_id, s.scored_at, s.snapshot_matches,
       s.answers, s.correct, s.unknown, s.false_public, s.false_authenticated,
       s.missing, s.extra, s.public_total, s.public_caught, """
    + _RUN_COLUMNS
    + """
FROM bench_scores s
JOIN """
    + _RUN_FACTS
    + """ f ON f.run_id = s.run_id
WHERE (:set_name IS NULL OR s.set_name = :set_name)
  AND (:case_id IS NULL OR s.case_id = :case_id)
ORDER BY f.started_at, s.run_id
"""
)

_VULNERABILITY_HISTORY = (
    """
SELECT s.run_id, s.set_name, s.case_id, s.scored_at,
       s.findings, s.tp, s.fp_trap, s.fp_unlisted, s.fn, s.tn, s.withheld, """
    + _RUN_COLUMNS
    + """
FROM vulnerability_scores s
JOIN """
    + _RUN_FACTS
    + """ f ON f.run_id = s.run_id
WHERE (:set_name IS NULL OR s.set_name = :set_name)
  AND (:case_id IS NULL OR s.case_id = :case_id)
ORDER BY f.started_at, s.run_id
"""
)

_AUTHORIZATION_HISTORY = (
    """
SELECT s.run_id, s.set_name, s.case_id, s.scored_at, s.snapshot_matches,
       s.caught, s.missed, s.false_alarms, s.protected_kept, s.not_listed, s.outside, """
    + _RUN_COLUMNS
    + """
FROM authorization_scores s
JOIN """
    + _RUN_FACTS
    + """ f ON f.run_id = s.run_id
WHERE (:set_name IS NULL OR s.set_name = :set_name)
  AND (:case_id IS NULL OR s.case_id = :case_id)
ORDER BY f.started_at, s.run_id
"""
)


@dataclass(frozen=True, slots=True)
class RunFacts:
    flow_name: str
    started_at: datetime
    ended_at: datetime | None
    note: str | None
    cost_usd: float | None
    billings: frozenset[Billing]
    input_tokens: int
    output_tokens: int

    @property
    def seconds(self) -> float | None:
        return None if self.ended_at is None else (self.ended_at - self.started_at).total_seconds()


@dataclass(frozen=True, slots=True)
class ScoreRecord:
    run_id: str
    set_name: str
    case_id: str
    scored_at: datetime
    snapshot_matches: bool
    counts: Counts
    run: RunFacts


@dataclass(frozen=True, slots=True)
class VulnerabilityRecord:
    run_id: str
    set_name: str
    case_id: str
    scored_at: datetime
    counts: VulnerabilityCounts
    run: RunFacts


@dataclass(frozen=True, slots=True)
class AuthorizationRecord:
    run_id: str
    set_name: str
    case_id: str
    scored_at: datetime
    snapshot_matches: bool
    counts: AuthorizationCounts
    run: RunFacts


class ScoreHistory:
    """Benchmark scores, kept as rows in `muninn.db` beside the runs they score."""

    def __init__(self, home: Path) -> None:
        self._database = home / "muninn.db"
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self._database)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            with conn:
                yield conn

    def save(
        self,
        run_id: str,
        set_name: str,
        case_id: str,
        counts: Counts,
        *,
        snapshot_matches: bool,
    ) -> None:
        values = [getattr(counts, column) for column in COUNT_COLUMNS]
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO bench_scores VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    set_name,
                    case_id,
                    datetime.now(UTC).isoformat(),
                    int(snapshot_matches),
                    *values,
                ),
            )

    def list_scores(
        self, set_name: str | None = None, case_id: str | None = None
    ) -> list[ScoreRecord]:
        with self._connect() as conn:
            rows = conn.execute(_HISTORY, {"set_name": set_name, "case_id": case_id}).fetchall()
        return [_record(row) for row in rows]

    def save_vulnerabilities(
        self, run_id: str, set_name: str, case_id: str, counts: VulnerabilityCounts
    ) -> None:
        values = [getattr(counts, column) for column in VULNERABILITY_COLUMNS]
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO vulnerability_scores VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, set_name, case_id, datetime.now(UTC).isoformat(), *values),
            )

    def list_vulnerability_scores(
        self, set_name: str | None = None, case_id: str | None = None
    ) -> list[VulnerabilityRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                _VULNERABILITY_HISTORY, {"set_name": set_name, "case_id": case_id}
            ).fetchall()
        return [_vulnerability_record(row) for row in rows]

    def save_authorization(
        self,
        run_id: str,
        set_name: str,
        case_id: str,
        counts: AuthorizationCounts,
        *,
        snapshot_matches: bool,
    ) -> None:
        values = [getattr(counts, column) for column in AUTHORIZATION_COLUMNS]
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO authorization_scores "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    set_name,
                    case_id,
                    datetime.now(UTC).isoformat(),
                    int(snapshot_matches),
                    *values,
                ),
            )

    def list_authorization_scores(
        self, set_name: str | None = None, case_id: str | None = None
    ) -> list[AuthorizationRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                _AUTHORIZATION_HISTORY, {"set_name": set_name, "case_id": case_id}
            ).fetchall()
        return [_authorization_record(row) for row in rows]


def _facts(row: sqlite3.Row) -> RunFacts:
    ended = row["ended_at"]
    return RunFacts(
        flow_name=row["flow_name"],
        started_at=datetime.fromisoformat(row["started_at"]),
        ended_at=None if ended is None else datetime.fromisoformat(ended),
        note=row["note"],
        cost_usd=row["cost_usd"],
        billings=frozenset(Billing(b) for b in (row["billings"] or "").split(",") if b),
        input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"],
    )


def _record(row: sqlite3.Row) -> ScoreRecord:
    return ScoreRecord(
        run_id=row["run_id"],
        set_name=row["set_name"],
        case_id=row["case_id"],
        scored_at=datetime.fromisoformat(row["scored_at"]),
        snapshot_matches=bool(row["snapshot_matches"]),
        counts=Counts(**{column: row[column] for column in COUNT_COLUMNS}),
        run=_facts(row),
    )


def _vulnerability_record(row: sqlite3.Row) -> VulnerabilityRecord:
    return VulnerabilityRecord(
        run_id=row["run_id"],
        set_name=row["set_name"],
        case_id=row["case_id"],
        scored_at=datetime.fromisoformat(row["scored_at"]),
        counts=VulnerabilityCounts(**{column: row[column] for column in VULNERABILITY_COLUMNS}),
        run=_facts(row),
    )


def _authorization_record(row: sqlite3.Row) -> AuthorizationRecord:
    return AuthorizationRecord(
        run_id=row["run_id"],
        set_name=row["set_name"],
        case_id=row["case_id"],
        scored_at=datetime.fromisoformat(row["scored_at"]),
        snapshot_matches=bool(row["snapshot_matches"]),
        counts=AuthorizationCounts(**{column: row[column] for column in AUTHORIZATION_COLUMNS}),
        run=_facts(row),
    )
