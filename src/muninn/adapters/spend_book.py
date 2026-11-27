import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from muninn.core.errors import SpendBookError
from muninn.core.spend import Payer, ProviderSpend

SCHEMA = """
CREATE TABLE IF NOT EXISTS spend (
    at TEXT NOT NULL,
    provider TEXT NOT NULL,
    usd REAL,
    run_id TEXT,
    node_id TEXT,
    note TEXT
);
CREATE INDEX IF NOT EXISTS spend_by_provider ON spend (provider);
CREATE INDEX IF NOT EXISTS spend_by_run ON spend (run_id);
CREATE TABLE IF NOT EXISTS caps (
    provider TEXT PRIMARY KEY,
    usd REAL NOT NULL,
    set_at TEXT NOT NULL
);
"""

BUSY_SECONDS = 30.0


def _now() -> str:
    return datetime.now(UTC).isoformat()


class LocalSpendBook:
    """The spending book at `<home>/spend.db`. Every operation opens its own connection, so the
    threads of one command and several commands at once can use it. The file is first touched by
    the first operation, so a run that never charges an API never needs it."""

    def __init__(self, home: Path) -> None:
        self._path = home / "spend.db"
        self._ready = False

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        try:
            if not self._ready:
                self._path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self._path, timeout=BUSY_SECONDS)) as conn, conn:
                if not self._ready:
                    conn.executescript(SCHEMA)
                    self._ready = True
                yield conn
        except (sqlite3.Error, OSError) as error:
            raise SpendBookError(f"cannot use the spending book {self._path}: {error}") from error

    def cap(self, provider: str) -> float | None:
        with self._connect() as conn:
            row = conn.execute("SELECT usd FROM caps WHERE provider = ?", (provider,)).fetchone()
        return None if row is None else float(row[0])

    def spent(self, provider: str) -> float:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(usd), 0.0) FROM spend WHERE provider = ?", (provider,)
            ).fetchone()
        return float(row[0])

    def capped_spend(self, provider: str) -> tuple[float, float] | None:
        with self._connect() as conn:
            conn.execute("BEGIN")
            capped = conn.execute("SELECT usd FROM caps WHERE provider = ?", (provider,)).fetchone()
            if capped is None:
                return None
            spent = conn.execute(
                "SELECT COALESCE(SUM(usd), 0.0) FROM spend WHERE provider = ?", (provider,)
            ).fetchone()
        return float(capped[0]), float(spent[0])

    def provider_spend(self, provider: str) -> ProviderSpend:
        with self._connect() as conn:
            cap, spent, unknown = conn.execute(
                "SELECT (SELECT usd FROM caps WHERE provider = ?), "
                "COALESCE(SUM(usd), 0.0), COALESCE(SUM(usd IS NULL), 0) "
                "FROM spend WHERE provider = ?",
                (provider, provider),
            ).fetchone()
        return ProviderSpend(None if cap is None else float(cap), float(spent), int(unknown))

    def add(self, payer: Payer, usd: float | None) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO spend (at, provider, usd, run_id, node_id) VALUES (?, ?, ?, ?, ?)",
                (_now(), payer.provider, usd, payer.run_id, payer.node_id),
            )

    def add_outside(self, provider: str, usd: float, note: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO spend (at, provider, usd, note) VALUES (?, ?, ?, ?)",
                (_now(), provider, usd, note),
            )

    def set_cap(self, provider: str, usd: float | None) -> None:
        with self._connect() as conn:
            if usd is None:
                conn.execute("DELETE FROM caps WHERE provider = ?", (provider,))
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO caps (provider, usd, set_at) VALUES (?, ?, ?)",
                    (provider, usd, _now()),
                )

    def providers(self) -> dict[str, ProviderSpend]:
        return self.snapshot(())[0]

    def run_spent(self, run_id: str) -> float:
        return self.snapshot((run_id,))[1][run_id]

    def snapshot(self, run_ids: Sequence[str]) -> tuple[dict[str, ProviderSpend], dict[str, float]]:
        with self._connect() as conn:
            conn.execute("BEGIN")
            caps = dict(conn.execute("SELECT provider, usd FROM caps").fetchall())
            lines = {
                provider: (float(spent), int(unknown))
                for provider, spent, unknown in conn.execute(
                    "SELECT provider, COALESCE(SUM(usd), 0.0), SUM(usd IS NULL) "
                    "FROM spend GROUP BY provider"
                )
            }
            runs = {
                run_id: float(
                    conn.execute(
                        "SELECT COALESCE(SUM(usd), 0.0) FROM spend WHERE run_id = ?", (run_id,)
                    ).fetchone()[0]
                )
                for run_id in run_ids
            }
        providers = {
            provider: ProviderSpend(caps.get(provider), *lines.get(provider, (0.0, 0)))
            for provider in sorted(caps.keys() | lines.keys())
        }
        return providers, runs
