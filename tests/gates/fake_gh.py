import json
import shlex
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path

LAUNCHER = """#!/bin/sh
exec {python} {script} "$@"
"""

PROGRAM = """import json
import sys
from pathlib import Path

here = Path(__file__).parent
arguments = sys.argv[1:]
with (here / "calls.jsonl").open("a") as log:
    log.write(json.dumps(arguments) + "\\n")
for reply in json.loads((here / "replies.json").read_text()):
    if arguments[: len(reply["prefix"])] == reply["prefix"]:
        sys.stdout.write(reply["stdout"])
        sys.stderr.write(reply["stderr"])
        sys.exit(reply["exit_code"])
sys.stderr.write("fake gh: no reply set for " + " ".join(arguments) + "\\n")
sys.exit(1)
"""


@dataclass(frozen=True, slots=True)
class FakeGh:
    """A stand-in for gh. It answers a call with the first reply whose prefix matches the start of
    the arguments, and fails a call that no reply covers."""

    directory: Path
    python: str = field(default=sys.executable)

    @property
    def program(self) -> Path:
        return self.directory / "gh"

    def install(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        script = self.directory / "gh.py"
        script.write_text(PROGRAM)
        self.program.write_text(
            LAUNCHER.format(python=shlex.quote(self.python), script=shlex.quote(str(script)))
        )
        self.program.chmod(self.program.stat().st_mode | stat.S_IXUSR)
        (self.directory / "replies.json").write_text("[]")
        (self.directory / "calls.jsonl").write_text("")

    def reply(self, *prefix: str, stdout: str = "", stderr: str = "", exit_code: int = 0) -> None:
        replies = self.directory / "replies.json"
        known = json.loads(replies.read_text())
        known.append(
            {"prefix": list(prefix), "stdout": stdout, "stderr": stderr, "exit_code": exit_code}
        )
        replies.write_text(json.dumps(known))

    @property
    def calls(self) -> list[list[str]]:
        lines = (self.directory / "calls.jsonl").read_text().splitlines()
        return [json.loads(line) for line in lines]
