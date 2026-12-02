import json
import os
import subprocess
import sys
from pathlib import Path

from devgates.paths import HOME_VARIABLE
from gates.test_merge_repo import Repo

REPOSITORY = Path(__file__).resolve().parents[2]
PLUGINS_VARIABLE = "DEVGATES_PSTACK_PLUGINS"
SESSION_VARIABLE = "CLAUDE_CODE_SESSION_ID"

FEATURE = """### Feature

**You own the design.** Plan, review, verify.

1. `how` over the affected subsystem.
2. `architect` for parallel design exploration.
3. Write the throughput checkpoint as four todo items:
   - **Blocking first steps.** Gates run before fan-out.
   - **Independent workstreams.** Disjoint files parallelize.
4. Delegate code-writing to a subagent
with a specific scope on a wrapped line.
   Then a second indented line.

5. Verify on the matching surface.

Code-coupled work goes to a single owner.

**Reply:** what you built.
"""
INVESTIGATION = """### Investigation

1. Route through the **how** skill.
2. Produce the output.
"""
NO_STEPS = """### Opening a PR

Invoked at the end of every other playbook.
"""


class PstackWorld:
    """A repository, a fake pstack install with three playbooks, and the plugin list naming it.
    `home` is where the record of a session must land, in the repository. `DEVGATES_HOME` points at
    `decoy`, which no record may reach."""

    def __init__(self, tmp_path: Path) -> None:
        self.repo = Repo(tmp_path / "repository")
        self.install = tmp_path / "pstack-install"
        playbooks = self.install / "skills" / "poteto-mode" / "playbooks"
        playbooks.mkdir(parents=True)
        (playbooks / "feature.md").write_text(FEATURE)
        (playbooks / "investigation.md").write_text(INVESTIGATION)
        (playbooks / "opening-a-pr.md").write_text(NO_STEPS)
        self.plugins = tmp_path / "installed_plugins.json"
        self.home = self.repo.path / ".audit" / "gates"
        self.decoy = tmp_path / "decoy-home"
        self.write_plugins(self.repo.path.resolve())

    def write_plugins(self, project: Path | None) -> None:
        entries = [
            {
                "scope": "local",
                "projectPath": "/somewhere/else",
                "installPath": "/does/not/exist",
            }
        ]
        if project is not None:
            entries.append(
                {"scope": "project", "projectPath": str(project), "installPath": str(self.install)}
            )
        self.plugins.write_text(
            json.dumps({"version": 2, "plugins": {"pstack@cursor-plugins": entries}})
        )

    def run(
        self, *arguments: str, session: str | None = "session-a", cwd: Path | None = None
    ) -> subprocess.CompletedProcess[str]:
        environment = {
            **os.environ,
            "PYTHONPATH": str(REPOSITORY),
            PLUGINS_VARIABLE: str(self.plugins),
            HOME_VARIABLE: str(self.decoy),
        }
        environment.pop(SESSION_VARIABLE, None)
        if session is not None:
            environment[SESSION_VARIABLE] = session
        return subprocess.run(
            [sys.executable, "-m", "devgates.pstack", *arguments],
            cwd=cwd or self.repo.path,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )


def record_file(home: Path, session: str) -> Path:
    return home / "pstack" / f"{session}.json"


def read_record(home: Path, session: str) -> dict[str, object]:
    loaded: dict[str, object] = json.loads(record_file(home, session).read_text())
    return loaded


def write_record(home: Path, session: str, marks: list[str | None]) -> None:
    steps = [
        {"n": number, "text": f"step {number}", "mark": mark, "note": None if mark is None else "x"}
        for number, mark in enumerate(marks, start=1)
    ]
    record = {
        "session": session,
        "playbook": "feature",
        "task": "a task",
        "opened_at": "2026-12-02T09:00:00+00:00",
        "steps": steps,
        "history": [],
    }
    record_file(home, session).parent.mkdir(parents=True, exist_ok=True)
    record_file(home, session).write_text(json.dumps(record))
