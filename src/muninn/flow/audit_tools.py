import json
from collections.abc import Callable
from pathlib import Path

from langchain_core.tools import BaseTool

from muninn.core.audit import ScriptRun
from muninn.flow.audit_check import FINDINGS_FILE, LEDGER_FILE, file_problem
from muninn.flow.folders import Folders, reply_tool
from muninn.flow.ports import SkillScripts

OUTPUT = "/output"


class AuditScriptTools:
    """The skill's Node.js scripts and the ledger helpers, as tools for the main agent.

    A script that cannot run raises ToolUnavailableError, which ends the node instead of becoming
    a reply.
    """

    def __init__(self, folders: Folders, output: Path, scripts: SkillScripts) -> None:
        self._folders = folders
        self._output = output
        self._scripts = scripts

    def validate_coverage_ledger(self) -> str:
        return self._validated(LEDGER_FILE, self._scripts.validate_coverage_ledger)

    def validate_findings(self) -> str:
        return self._validated(FINDINGS_FILE, self._scripts.validate_findings)

    def coverage_id(self, canonical_refs: dict[str, str]) -> str:
        return self._scripts.coverage_id(canonical_refs)

    def sort_coverage_ledger(self) -> str:
        path = f"{OUTPUT}/{LEDGER_FILE}"
        sorted_text = self._folders.rewrite_file(path, self._scripts.sorted_ledger)
        return f"sorted {len(json.loads(sorted_text))} coverage units in {path}"

    def tools(self) -> list[BaseTool]:
        return [
            reply_tool(
                self.validate_coverage_ledger,
                f"Run the skill's validate-coverage-ledger.cjs on {OUTPUT}/{LEDGER_FILE}. "
                "Returns its exit code and output.",
            ),
            reply_tool(
                self.validate_findings,
                f"Run the skill's validate-findings.cjs on {OUTPUT}/{FINDINGS_FILE}. "
                "Returns its exit code and output.",
            ),
            reply_tool(
                self.coverage_id,
                "The coverage ID of a unit by the skill's rule. canonical_refs is an object of "
                "strings with surface, boundary, subsystem and attack_class, and lifecycle when "
                "the unit uses it.",
            ),
            reply_tool(
                self.sort_coverage_ledger,
                f"Rewrite {OUTPUT}/{LEDGER_FILE} with its units in the order the validator "
                "requires, by coverage_id.",
            ),
        ]

    def _validated(self, name: str, validate: Callable[[Path], ScriptRun]) -> str:
        path = self._output / name
        problem = file_problem(path)
        if problem is not None:
            raise ValueError(problem)
        run = validate(path)
        return f"exit code {run.exit_code}\n{run.output.strip()}"
