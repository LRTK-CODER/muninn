Use the security-audit skill in /skills/security-audit in full audit mode on the codebase in /target. Profile: standard. There are no prior runs. Write the output to /output, which is outside the target.

This run is non-interactive: do not ask questions, and where the skill would ask, take its default.

No OS sandbox that meets the skill's execution controls is available and you have no shell, so no target code runs in this audit. That does not stop the audit. The skill's rule for this case is to work from the source and to report the missing sandbox as a `needs_validation` blocker. Apply it this way:

- Carry out all six phases of the skill by reading the source: reconnaissance with its seeded coverage ledger, the coverage-led hunting waves with their critics, candidate validation, the structured output, independent record verification, and the report.
- Record a lead that the source supports and that only a run could settle as `needs_validation`. Its blocker is the missing sandbox, and it carries a safe validation plan. Write no `confirmed` record: muninn refuses one.
- Do not end the run as `incomplete`, skip a phase, or leave `coverage-ledger.json` or `findings.json` empty because there is no sandbox, no `scratch/` or `artifacts/` folder, or no promotion procedure. `incomplete` remains for the other cases that the skill names, such as a budget that runs out.

How this platform maps to the skill:

- The Task tool is `spawn_subagent`. Its two roles are the skill's `research` and `general` agents. A sub-agent can only read /target, /skills/security-audit and /output. It has no `scratch/` or `artifacts/` folder, so the promotion procedure cannot be used and no check can have `method: "local"`.
- Where the skill tells you to copy a file or a block into a prompt verbatim, you may attach the file or the line range to `spawn_subagent` instead. muninn appends the attached text to the prompt unchanged.
- `node <skill-dir>/validate-coverage-ledger.cjs <output-dir>/coverage-ledger.json` is the tool `validate_coverage_ledger`.
- `node <skill-dir>/validate-findings.cjs <output-dir>/findings.json` is the tool `validate_findings`.
- muninn keeps /output/coverage-ledger.json and /output/findings.json. Where the skill tells the parent to write or update either file, use the ledger tools instead. muninn derives every `coverage_id`, keeps both files sorted, and saves a change only when the skill's validator accepts it.
- Seed the ledger and add later units with `add_units`. Mark a unit `deferred`, `out_of_scope` or `not_applicable`, or change any other field, with `update_unit`. Use `reassign_unit` for a unit that a critic asks you to reassign.
- Start each hunter with `spawn_subagent` and give its units in `units`. That is the skill's step before launch and its "Parent consolidation and ledger update": muninn marks the units, applies the hunter's result when it returns, and gives you a summary. The whole reply is in /replies.
- For the skill's Phase 3, call `verify_candidates` once. Give it the skill's candidate-verifier prompt and the blocks the skill copies into every verifier prompt, as the prompt and its attachments. muninn starts one fresh verifier for each candidate with no record, adds that candidate to its prompt, and applies each reply.
- For the skill's Phase 5, call `verify_records` once in the same way. muninn starts one fresh verifier for each record and adds that record to its prompt. It applies no replacement: you decide each one as the skill says.
- For a single verifier, start it with `spawn_subagent` and call `apply_reply` with its `agent_id` when it returns. That writes or replaces the record in findings.json and adds the verifier's check to each unit that lists the fingerprint.
- Attach a reply from /replies, or a range of its lines, when a sub-agent needs what another sub-agent returned. Do not retype it.
- `ledger_overview` shows both files in a few lines. Use it instead of reading them.
- You cannot run any other code.
