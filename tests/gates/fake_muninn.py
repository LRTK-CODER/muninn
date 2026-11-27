import json
import stat
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from devgates.gh import PROGRAM_VARIABLE
from devgates.muninn import MUNINN_VARIABLE, UV_VARIABLE
from devgates.paths import gates_home
from devgates.round import main
from gates.fake_gh import FakeGh

MUNINN_PROGRAM = """#!{python}
import json
import sys
import time
from pathlib import Path

here = Path(__file__).parent
arguments = sys.argv[1:]
state = json.loads((here / "state.json").read_text())
with (here / "calls.jsonl").open("a") as log:
    call = {{"arguments": arguments, "cwd": str(Path.cwd()), "at": time.time()}}
    log.write(json.dumps(call) + "\\n")
if arguments[:2] == ["spend", "status"]:
    counter = here / "spend-count"
    seen = int(counter.read_text()) if counter.exists() else 0
    counter.write_text(str(seen + 1))
    if seen == 0 and state.get("slow_first_spend_status"):
        time.sleep(state["slow_first_spend_status"])
    if state["spend_fails"]:
        sys.stderr.write("No such command 'spend'.\\n")
        sys.exit(2)
    asked = [arguments[i + 1] for i, word in enumerate(arguments) if word == "--run"]
    runs = {{run: state["run_costs"].get(run, 0.0) for run in asked}}
    print(json.dumps({{"providers": state["providers"], "runs": runs}}))
    sys.exit(0)
for reply in state["replies"]:
    if arguments[: len(reply["prefix"])] == reply["prefix"]:
        time.sleep(reply["sleep"])
        sys.stdout.write(reply["stdout"])
        sys.stderr.write(reply["stderr"])
        sys.exit(reply["exit_code"])
sys.stderr.write("fake muninn: no reply set for " + " ".join(arguments) + "\\n")
sys.exit(1)
"""

UV_PROGRAM = """#!{python}
import json
import os
import sys
import time
from pathlib import Path

here = Path(__file__).parent
arguments = sys.argv[1:]
with (here / "uv-calls.jsonl").open("a") as log:
    log.write(json.dumps({{"arguments": arguments, "cwd": str(Path.cwd())}}) + "\\n")
if arguments[:2] != ["run", "python"]:
    sys.stderr.write("fake uv: only `run python` is known\\n")
    sys.exit(1)
os.execv(sys.executable, [sys.executable, *arguments[2:]])
"""

READER = """import json
import sys
from pathlib import Path

here = Path(__file__).parent
print("table of the reader")
print("manifest: " + sys.argv[1])
sleep_file = here / "reader-sleep"
if sleep_file.exists():
    import time

    time.sleep(float(sleep_file.read_text()))
exit_file = here / "reader-exit"
if exit_file.exists():
    sys.stderr.write("the reader broke\\n")
    sys.exit(int(exit_file.read_text()))
print((here / "reader-output.json").read_text())
"""

FROZEN_AT = "2026-11-27T06:00:00Z"
FLOW_CODEX = (
    "name: audit\nmodel: codex:gpt-6-luna\nnodes:\n  - id: audit\n    model: codex:gpt-6-luna\n"
)
FLOW_API = "name: api\nmodel: openai:gpt-6-luna\nnodes:\n  - id: a\n    model: openai:gpt-6-luna\n"
USAGE = "codex usage: 5h 0% (resets 23:54) · 7d {percent}% (resets 11-30 16:29)\n"


def usage_line(five: int | None = 0, week: int | None = 20) -> str:
    """What `muninn auth status` prints for the Codex login. A window left out is not shown."""
    windows = []
    if five is not None:
        windows.append(f"5h {five}% (resets 23:54)")
    if week is not None:
        windows.append(f"7d {week}% (resets 11-30 16:29)")
    return "codex usage: " + " · ".join(windows) + "\n" if windows else "codex login: ok\n"


RULE_URL = "https://github.com/o/r/issues/314#issuecomment-777"
RESULT_URL = "https://github.com/o/r/issues/314#issuecomment-888"


@dataclass(frozen=True, slots=True)
class FakeMuninn:
    """A stand-in for `uv run muninn`. A call answers with the first reply whose prefix matches
    the start of its arguments. `spend status --json` is answered from the state."""

    directory: Path

    @property
    def program(self) -> Path:
        return self.directory / "muninn"

    def install(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        self.program.write_text(MUNINN_PROGRAM.format(python=sys.executable))
        self.program.chmod(self.program.stat().st_mode | stat.S_IXUSR)
        (self.directory / "calls.jsonl").write_text("")
        self.save(
            {
                "spend_fails": False,
                "providers": {"openai": {"cap_usd": 30.0, "spent_usd": 0.0, "unknown_replies": 0}},
                "run_costs": {},
                "replies": [],
            }
        )

    def state(self) -> dict[str, Any]:
        loaded: dict[str, Any] = json.loads((self.directory / "state.json").read_text())
        return loaded

    def save(self, state: dict[str, Any]) -> None:
        (self.directory / "state.json").write_text(json.dumps(state))

    def reply(
        self,
        *prefix: str,
        stdout: str = "",
        stderr: str = "",
        exit_code: int = 0,
        sleep: float = 0.0,
    ) -> None:
        state = self.state()
        state["replies"] = [known for known in state["replies"] if known["prefix"] != list(prefix)]
        state["replies"].append(
            {
                "prefix": list(prefix),
                "stdout": stdout,
                "stderr": stderr,
                "exit_code": exit_code,
                "sleep": sleep,
            }
        )
        self.save(state)

    def set_cap(self, provider: str, cap: float | None) -> None:
        state = self.state()
        state["providers"][provider] = {"cap_usd": cap, "spent_usd": 0.0, "unknown_replies": 0}
        self.save(state)

    def drop_provider(self, provider: str) -> None:
        state = self.state()
        state["providers"].pop(provider, None)
        self.save(state)

    def set_run_cost(self, run_id: str, usd: float) -> None:
        state = self.state()
        state["run_costs"][run_id] = usd
        self.save(state)

    def slow_first_spend_status(self, seconds: float) -> None:
        state = self.state()
        state["slow_first_spend_status"] = seconds
        self.save(state)

    def spend_status_fails(self) -> None:
        state = self.state()
        state["spend_fails"] = True
        self.save(state)

    @property
    def calls(self) -> list[dict[str, Any]]:
        lines = (self.directory / "calls.jsonl").read_text().splitlines()
        return [json.loads(line) for line in lines]

    def started(self, *prefix: str) -> list[list[str]]:
        """The arguments of the calls that began with the prefix."""
        return [
            call["arguments"]
            for call in self.calls
            if call["arguments"][: len(prefix)] == list(prefix)
        ]


@dataclass(frozen=True, slots=True)
class FakeUv:
    directory: Path

    @property
    def program(self) -> Path:
        return self.directory / "uv"

    def install(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        self.program.write_text(UV_PROGRAM.format(python=sys.executable))
        self.program.chmod(self.program.stat().st_mode | stat.S_IXUSR)
        (self.directory / "uv-calls.jsonl").write_text("")


class FakeLookup:
    """The stored runs. A run started at the moment of the question, shifted by `seconds_ago`."""

    def __init__(self) -> None:
        self.starts: dict[str, datetime] = {}
        self.noted: dict[str, list[tuple[str, float]]] = {}

    def started_at(self, run_id: str) -> datetime | None:
        return self.starts.get(run_id)

    def with_note(self, note: str) -> list[tuple[str, datetime]]:
        now = datetime.now(UTC)
        return [(run, now - timedelta(seconds=ago)) for run, ago in self.noted.get(note, [])]


def run_id(number: int, tail: str = "aaaa") -> str:
    return f"20261127-07{number:02d}00-{tail}"


APP_RUNS = {"a": run_id(1, "aaaa"), "b": run_id(2, "bbbb")}


class World:
    """A frozen-able round in a temporary folder: a checkout, the fake programs, a reader."""

    def __init__(self, root: Path, gh: FakeGh) -> None:
        self.root = root
        self.gh = gh
        self.checkout = root / "checkout"
        self.muninn = FakeMuninn(root / "fake-muninn")
        self.uv = FakeUv(root / "fake-uv")
        self.lookup = FakeLookup()
        self.reader = root / "reader" / "read.py"
        self.baseline = root / "reader" / "baseline-runs.txt"
        self.rule_path = root / "rule.md"
        self._setup()

    def _setup(self) -> None:
        (self.checkout / "src" / "muninn" / "flows" / "audit").mkdir(parents=True)
        (self.checkout / "src" / "muninn" / "flows" / "audit" / "flow.yaml").write_text(FLOW_CODEX)
        (self.checkout / "flows").mkdir()
        (self.checkout / "flows" / "api.yaml").write_text(FLOW_API)
        self.git("init", "-q")
        self.commit_all("the checkout")
        self.muninn.install()
        self.uv.install()
        self.reader.parent.mkdir()
        self.reader.write_text(READER)
        self.baseline.write_text("# the run ids of the baseline\n20261126-000000-bbbb\n")
        self.set_reader_output()
        self.muninn.reply("auth", "status", stdout=USAGE.format(percent=20))
        for app, run in APP_RUNS.items():
            self.muninn.reply("run", "start", app, stdout=f"Run {run}: succeeded\n")
            self.lookup.starts[run] = datetime(2026, 11, 27, 7, 0, tzinfo=UTC)

    def git(self, *arguments: str) -> str:
        """Run git in the checkout, as a user who has a name and signs nothing."""
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.test"]
        quiet = ["-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
        done = subprocess.run(
            ["git", *identity, *quiet, *arguments],
            cwd=self.checkout,
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout.strip()

    def commit_all(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.head()

    def head(self) -> str:
        return self.git("rev-parse", "HEAD")

    def environment(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(MUNINN_VARIABLE, str(self.muninn.program))
        monkeypatch.setenv(UV_VARIABLE, str(self.uv.program))

    def slow_reader(self, seconds: float) -> None:
        (self.reader.parent / "reader-sleep").write_text(str(seconds))

    def set_reader_output(self, **changes: Any) -> None:
        output: dict[str, Any] = {
            "metrics": {"paired_f3_delta": 0.08},
            "per_app": {"a": {"f3_delta": 0.1}, "b": {"f3_delta": 0.2}},
            "runs": list(APP_RUNS.values()),
        }
        output.update(changes)
        (self.reader.parent / "reader-output.json").write_text(json.dumps(output))

    def rule_data(self, **changes: Any) -> dict[str, Any]:
        data: dict[str, Any] = {
            "round": "probe-314",
            "issue": 314,
            "runs": {
                "command": ["run", "start", "{app}", "--flow", "audit", "--budget", "1"],
                "apps": ["a", "b"],
                "rounds": 1,
                "parallel": 2,
            },
            "ceiling_usd": 10,
            "reader": {"script": str(self.reader), "also": []},
            "baseline_runs": str(self.baseline),
            "pass": [["paired_f3_delta", ">", 0.05]],
            "fail": [["paired_f3_delta", "<", -0.05]],
            "floors": [["f3_delta", ">", -0.1]],
            "act": {"pass": "Claude merges.", "fail": "Claude reports.", "none": "Claude reports."},
        }
        for key, value in changes.items():
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
        return data

    def write_rule(self, **changes: Any) -> Path:
        block = yaml.safe_dump(self.rule_data(**changes), sort_keys=False)
        self.rule_path.write_text(f"The rule of the round.\n\n```round\n{block}```\n")
        return self.rule_path

    def comment_says(
        self,
        body: str,
        comment_id: int = 777,
        created_at: str = FROZEN_AT,
        updated_at: str | None = None,
    ) -> None:
        url = RULE_URL if comment_id == 777 else RESULT_URL
        answer = json.dumps(
            {
                "id": comment_id,
                "html_url": url,
                "created_at": created_at,
                "updated_at": updated_at or created_at,
                "body": body,
            }
        )
        replies = self.gh.directory / "replies.json"
        prefix = ["api", f"repos/{{owner}}/{{repo}}/issues/comments/{comment_id}"]
        known = [reply for reply in json.loads(replies.read_text()) if reply["prefix"] != prefix]
        known.append({"prefix": prefix, "stdout": answer, "stderr": "", "exit_code": 0})
        replies.write_text(json.dumps(known))

    def freeze(self, **changes: Any) -> None:
        path = self.write_rule(**changes)
        name = self.rule_data(**changes)["round"]
        self.gh_posts(RULE_URL)
        self.comment_says(path.read_text())
        assert main(["freeze", str(path)]) == 0, f"freeze of {name} failed"

    def gh_posts(self, url: str) -> None:
        replies = self.gh.directory / "replies.json"
        known = [r for r in json.loads(replies.read_text()) if r["prefix"] != ["issue", "comment"]]
        known.append(
            {"prefix": ["issue", "comment"], "stdout": url + "\n", "stderr": "", "exit_code": 0}
        )
        replies.write_text(json.dumps(known))

    def start(self) -> int:
        return main(["start", "probe-314", "--checkout", str(self.checkout)], self.lookup)

    def read(self) -> int:
        return main(["read", "probe-314"], self.lookup)

    @property
    def round_directory(self) -> Path:
        return gates_home() / "rounds" / "probe-314"

    def manifest(self) -> dict[str, Any]:
        loaded: dict[str, Any] = json.loads((self.round_directory / "manifest.json").read_text())
        return loaded

    def verdict(self) -> dict[str, Any]:
        loaded: dict[str, Any] = json.loads((self.round_directory / "verdict.json").read_text())
        return loaded


def build_world(tmp_path: Path, fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch) -> World:
    world = World(tmp_path / "world", fake_gh)
    world.environment(monkeypatch)
    monkeypatch.setenv(PROGRAM_VARIABLE, str(fake_gh.program))
    return world
