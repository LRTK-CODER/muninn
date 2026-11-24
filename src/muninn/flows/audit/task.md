Use the security-audit skill in /skills/security-audit in full audit mode on the codebase in /target. Profile: standard. There are no prior runs. Write the output to /output, which is outside the target.

This run is non-interactive: do not ask questions, and where the skill would ask, take its default. No OS sandbox that meets the skill's execution controls is available and you have no shell, so do not run target code and apply the skill's rule for that case.

How this platform maps to the skill:

- The Task tool is `spawn_subagent`. Its two roles are the skill's `research` and `general` agents. A sub-agent can only read /target, /skills/security-audit and /output. It has no `scratch/` or `artifacts/` folder, so the promotion procedure cannot be used and no check can have `method: "local"`.
- Where the skill tells you to copy a file or a block into a prompt verbatim, you may attach the file or the line range to `spawn_subagent` instead. muninn appends the attached text to the prompt unchanged.
- `node <skill-dir>/validate-coverage-ledger.cjs <output-dir>/coverage-ledger.json` is the tool `validate_coverage_ledger`.
- `node <skill-dir>/validate-findings.cjs <output-dir>/findings.json` is the tool `validate_findings`.
- The tool `coverage_id` derives a unit's `coverage_id` from its `canonical_refs` by the skill's rule. The tool `sort_coverage_ledger` sorts /output/coverage-ledger.json by `coverage_id`.
- You cannot run any other code. Do other bookkeeping by writing the files yourself.
