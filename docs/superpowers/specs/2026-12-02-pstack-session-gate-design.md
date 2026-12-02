# pstack session gate: design

- Date: 2026-12-02
- Decided by: Claude, after the owner said on 2026-12-02 that the part where the development process is skipped must be fixed first. The owner said on 2026-11-27 that working rules are fixed with a hook or a checked command, not more text. The owner has not read this text.

## Intent

Claude's development process is the pstack poteto-mode playbook that `.claude/skills/start-pstack/SKILL.md` opens once per session, plus `.claude/rules/`. Nothing checks it. On 2026-12-02 a session that restarted did not open pstack again, and the session before it opened pstack but kept no list of the playbook's steps and skipped the number checklist. A paid run then started on an estimate that had not been measured.

## Goals

- A session cannot commit, push, open or merge a pull request, post to GitHub, freeze or start a round, or edit the repository's code and rules until it has opened pstack in that session with a named playbook.
- Opening pstack prints the playbook's steps and keeps them in a record of the session.
- A session cannot merge while a step of its record is neither marked done nor skipped with a reason.

## Non-goals

- Checking that a step marked done was done well. The mark and its note are what a reviewer reads.
- Gating reads, answers to the owner, `devgates.checks` and `devgates.review`.
- Gating a person who runs a command in a plain terminal. With no `CLAUDE_CODE_SESSION_ID`, the merge rule passes.

## Approaches

| Approach | Trade-off |
|---|---|
| A. A record per session written by `devgates.pstack`, read by the hook and by `devgates.merge` (chosen) | The hook and the command agree on one file. The hook stays a reader. |
| B. Only a SessionStart hook that injects a reminder | It is text again, which failed. |
| C. Gate every Bash call | Blocks reading and answering. Too wide. |

## The how

- `devgates/pstack.py`, run as `uv run python -m devgates.pstack`:
  - `open <playbook> --task "<goal>"` reads `CLAUDE_CODE_SESSION_ID`, finds the pstack install as `start-pstack` does (`~/.claude/plugins/installed_plugins.json`, entry `pstack@cursor-plugins` whose `projectPath` is the main checkout), reads `skills/poteto-mode/playbooks/<playbook>.md`, takes its numbered steps, writes `gates_home()/pstack/<session>.json` and prints the steps. Opening again keeps the earlier task in the record's history and starts the new list.
  - `done <n> --note "<what shows it>"` and `skip <n> --reason "<why>"` mark a step. An empty note or reason is refused.
  - `status` prints the steps and their marks.
  - A pure `unfinished(record)` gives the steps still open.
- The hook `gate_raw_commands.py` reads `session_id` from its input. When `gates_home()/pstack/<session_id>.json` does not exist, it refuses `git commit`, `git push`, `gh pr create`, `devgates.post`, `devgates.merge`, `devgates.round freeze|start|post`, and Write or Edit of a file inside the repository or one of its worktrees, except under `.audit/` and `docs/handoff/`. The refusal names the command to run. The hook finds the main checkout with `git rev-parse --git-common-dir`, as `devgates/paths.py` does, without importing devgates.
- `devgates.merge` gets a rule `pstack_steps`: when `CLAUDE_CODE_SESSION_ID` is set, the record must exist and `unfinished` must be empty.
- `start-pstack` gets one more step: run `devgates.pstack open` with the matched playbook.

## Left to the builder

- How a numbered step is cut from the playbook file (a line that starts with a number and a period, up to the next such line).
- Test layout: hook tests send `session_id` through `run_hook`; command tests use the `DEVGATES_HOME` fixture.

## Checks

- A fresh session with no record is refused on a commit and on an Edit under `src/`, and allowed on reads, `devgates.pstack open` and Edit under `.audit/`.
- After `open`, the same calls pass. `devgates.merge` refuses while a step is open and names it.
- The session ID that the hook gets equals `CLAUDE_CODE_SESSION_ID` in the session's Bash, checked in a real session.
