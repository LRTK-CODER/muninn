import json
import os
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from muninn.core.audit import ScriptRun
from muninn.core.errors import ToolUnavailableError

TIME_LIMIT_SECONDS = 60.0
NODE = "node"
LEDGER_VALIDATOR = "validate-coverage-ledger.cjs"
FINDINGS_VALIDATOR = "validate-findings.cjs"
NOT_RUN = -1

_HELPER_SOURCE = """
const fs = require("node:fs");
const path = require("node:path");
let input;
const load = (name) => require(path.join(input.skill_folder, name));
const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const operations = {
  load: () => {
    load("validate-coverage-ledger.cjs");
    load("validate-findings.cjs");
    return null;
  },
  coverage_id: () => load("validate-coverage-ledger.cjs").canonicalCoverageId(input.data),
  sorted_ledger: () => {
    const skill = load("validate-coverage-ledger.cjs");
    const limit = skill.LIMITS.inputBytes;
    const refuseOver = (text, what) => {
      const size = Buffer.byteLength(text, "utf8");
      if (size > limit) {
        throw new TypeError(
          what + " " + size + " bytes, over the validator's " + limit + " byte limit"
        );
      }
    };
    refuseOver(input.data, "the ledger is");
    try {
      skill.preflightJsonText(input.data);
    } catch (preflightError) {
      try {
        JSON.parse(input.data);
      } catch (error) {
        throw new TypeError("the ledger is not valid JSON: " + error.message);
      }
      throw new TypeError("the validator refuses the ledger: " + preflightError.message);
    }
    let units;
    try {
      units = JSON.parse(input.data);
    } catch (error) {
      throw new TypeError("the ledger is not valid JSON: " + error.message);
    }
    const hasId = (unit) => isObject(unit) && typeof unit.coverage_id === "string";
    if (!Array.isArray(units) || !units.every(hasId)) {
      throw new TypeError(
        "the ledger must be a JSON array of objects that each have a string coverage_id"
      );
    }
    const byId = (left, right) => {
      if (left.coverage_id < right.coverage_id) return -1;
      return left.coverage_id > right.coverage_id ? 1 : 0;
    };
    const sorted = JSON.stringify([...units].sort(byId), null, 2);
    refuseOver(sorted, "the sorted ledger would be");
    return sorted;
  },
};
let answer;
try {
  input = JSON.parse(fs.readFileSync(0, "utf8"));
  answer = { value: operations[input.operation]() };
} catch (error) {
  answer = { error: String(error && error.message ? error.message : error) };
}
process.stdout.write(JSON.stringify(answer));
"""


class NodeSkillScripts:
    """Runs the skill's Node.js scripts unchanged, in child processes that see only PATH.

    A validator that cannot run comes back as a ScriptRun with exit code -1 and the reason as its
    output, so the caller reports it like a failed validation. The other two operations raise
    ToolUnavailableError when Node.js cannot run them.
    """

    def __init__(self, skill_folder: Path, time_limit_seconds: float = TIME_LIMIT_SECONDS) -> None:
        self._folder = skill_folder.resolve()
        self._time_limit_seconds = time_limit_seconds

    def prepare(self) -> None:
        for name in (LEDGER_VALIDATOR, FINDINGS_VALIDATOR):
            if not (self._folder / name).is_file():
                raise ToolUnavailableError(
                    f"The skill script {name} is missing from {self._folder}, so Node.js has "
                    "nothing to run."
                )
        answer = self._helper("load", None)
        if "error" in answer:
            raise ToolUnavailableError(
                "This Node.js cannot load the skill's validation scripts: "
                f"{_first_line(answer['error'])}. Install a current Node.js."
            )

    def validate_coverage_ledger(self, path: Path) -> ScriptRun:
        return self._validator(LEDGER_VALIDATOR, path)

    def validate_findings(self, path: Path) -> ScriptRun:
        return self._validator(FINDINGS_VALIDATOR, path)

    def coverage_id(self, canonical_refs: Mapping[str, str]) -> str:
        if not isinstance(canonical_refs, Mapping):
            raise ValueError(  # noqa: TRY004
                "coverage_id needs a mapping of reference names to strings"
            )
        answer = self._helper("coverage_id", dict(canonical_refs))
        if "error" in answer:
            raise ValueError(answer["error"])
        return str(answer["value"])

    def sorted_ledger(self, ledger_json: str) -> str:
        answer = self._helper("sorted_ledger", ledger_json)
        if "error" in answer:
            raise ValueError(answer["error"])
        return str(answer["value"])

    def _validator(self, name: str, path: Path) -> ScriptRun:
        node = _find_node()
        if node is None:
            return ScriptRun(exit_code=NOT_RUN, output=_NODE_MISSING)
        try:
            done = subprocess.run(  # noqa: S603
                [node, str(self._folder / name), str(path)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                env=_child_environment(),
                timeout=self._time_limit_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return ScriptRun(
                exit_code=NOT_RUN,
                output=f"{name} did not finish within {self._time_limit_seconds:g} seconds",
            )
        except OSError as error:
            return ScriptRun(exit_code=NOT_RUN, output=f"Node.js could not be started: {error}")
        return ScriptRun.capture(done.returncode, done.stdout, done.stderr)

    def _helper(self, operation: str, data: object) -> dict[str, Any]:
        try:
            request = json.dumps(
                {"skill_folder": str(self._folder), "operation": operation, "data": data},
                allow_nan=False,
            )
        except (TypeError, ValueError, RecursionError) as error:
            raise ValueError(
                f"The argument cannot be sent to the skill as JSON: {error}"
            ) from error
        node = _find_node()
        if node is None:
            raise ToolUnavailableError(_NODE_MISSING)
        try:
            done = subprocess.run(  # noqa: S603
                [node, "-e", _HELPER_SOURCE],
                input=request,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                env=_child_environment(),
                timeout=self._time_limit_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise ToolUnavailableError(
                f"Node.js did not answer within {self._time_limit_seconds:g} seconds"
            ) from error
        except OSError as error:
            raise ToolUnavailableError(f"Node.js could not be started: {error}") from error
        try:
            answer = json.loads(done.stdout)
        except ValueError:
            answer = None
        if (
            done.returncode != 0
            or not isinstance(answer, dict)
            or ("value" in answer) == ("error" in answer)
        ):
            raise ToolUnavailableError(
                f"Node.js could not run the skill's scripts: {_error_line(done.stderr)}"
            )
        return answer


_NODE_MISSING = (
    "The audit flow runs the skill's scripts with Node.js, but the node command is not on PATH. "
    "Install Node.js."
)


def _child_environment() -> dict[str, str]:
    return {"PATH": os.environ["PATH"]} if "PATH" in os.environ else {}


def _find_node() -> str | None:
    return shutil.which(NODE, path=_child_environment().get("PATH"))


def _first_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[0] if lines else "no reason given"


def _error_line(text: str) -> str:
    lines = text.strip().splitlines()
    for line in lines:
        if "Error" in line:
            return line
    return lines[-1] if lines else "no reason given"
