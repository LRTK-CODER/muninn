import json
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

PROGRAM = """#!{python}
import json
import os
import sys
from pathlib import Path

here = Path(__file__).parent
with (here / "calls.jsonl").open("a") as log:
    log.write(json.dumps({{"arguments": sys.argv[1:], "codex_home": os.environ.get("CODEX_HOME")}}))
    log.write("\\n")
reply = json.loads((here / "reply.json").read_text())
sys.stdout.write(reply["stdout"])
sys.stderr.write(reply["stderr"])
sys.exit(reply["exit_code"])
"""


@dataclass(frozen=True, slots=True)
class CodexCall:
    arguments: list[str]
    codex_home: str | None


@dataclass(frozen=True, slots=True)
class FakeCodex:
    """A stand-in for codex. It logs the arguments and CODEX_HOME it received and prints one
    configured reply."""

    directory: Path

    @property
    def program(self) -> Path:
        return self.directory / "codex"

    def install(self, stdout: str = "", stderr: str = "", exit_code: int = 0) -> "FakeCodex":
        self.directory.mkdir(parents=True, exist_ok=True)
        self.program.write_text(PROGRAM.format(python=sys.executable))
        self.program.chmod(self.program.stat().st_mode | stat.S_IXUSR)
        (self.directory / "calls.jsonl").write_text("")
        reply = {"stdout": stdout, "stderr": stderr, "exit_code": exit_code}
        (self.directory / "reply.json").write_text(json.dumps(reply))
        return self

    @property
    def calls(self) -> list[CodexCall]:
        lines = (self.directory / "calls.jsonl").read_text().splitlines()
        return [CodexCall(**json.loads(line)) for line in lines]
