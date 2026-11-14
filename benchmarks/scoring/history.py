import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from benchmarks.scoring.score import Counts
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

_HISTORY = """
SELECT s.run_id, s.set_name, s.case_id, s.scored_at, s.snapshot_matches,
       s.answers, s.correct, s.unknown, s.false_public, s.false_authenticated,
       s.missing, s.extra, s.public_total, s.public_caught,
       r.project, r.started_at, r.ended_at, r.note,
       CASE WHEN COUNT(n.run_id) = COUNT(n.cost_usd)
            THEN COALESCE(SUM(n.cost_usd), 0) END AS cost_usd,
       GROUP_CONCAT(DISTINCT n.billing) AS billings,
       COALESCE(SUM(n.input_tokens), 0) AS input_tokens,
       COALESCE(SUM(n.output_tokens), 0) AS output_tokens
FROM bench_scores s
JOIN runs r ON r.id = s.run_id
LEFT JOIN node_runs n ON n.run_id = s.run_id
WHERE (:set_name IS NULL OR s.set_name = :set_name)
  AND (:case_id IS NULL OR s.case_id = :case_id)
GROUP BY s.run_id, s.set_name, s.case_id
ORDER BY r.started_at, s.run_id
"""


@dataclass(frozen=True, slots=True)
class ScoreRecord:
    run_id: str
    set_name: str
    case_id: str
    scored_at: datetime
    snapshot_matches: bool
    counts: Counts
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


def _record(row: sqlite3.Row) -> ScoreRecord:
    ended = row["ended_at"]
    return ScoreRecord(
        run_id=row["run_id"],
        set_name=row["set_name"],
        case_id=row["case_id"],
        scored_at=datetime.fromisoformat(row["scored_at"]),
        snapshot_matches=bool(row["snapshot_matches"]),
        counts=Counts(**{column: row[column] for column in COUNT_COLUMNS}),
        started_at=datetime.fromisoformat(row["started_at"]),
        ended_at=None if ended is None else datetime.fromisoformat(ended),
        note=row["note"],
        cost_usd=row["cost_usd"],
        billings=frozenset(Billing(b) for b in (row["billings"] or "").split(",") if b),
        input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"],
    )
