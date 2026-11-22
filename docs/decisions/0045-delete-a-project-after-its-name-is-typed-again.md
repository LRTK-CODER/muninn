# 0045. Delete a project with all its records, after its name is typed again

- Status: accepted
- Date: 2026-11-22
- Issue: #84
- Decided by: Claude. The user chose #84 as the next work on 2026-11-22 and said to go on without asking. The user has not read this text.

## Decision

`muninn project delete <name>` removes a project for good: its folder (the source and the run records), the score records and checkpoints of its runs, and its rows in `node_runs`, `runs` and `projects`. It first prints how many runs and score records go, then asks for the project name again. `--yes` skips that question, and with no terminal and no `--yes` nothing is deleted. It refuses while a run of the project is held by another process.

The files go first and the database rows second, so a project left half deleted still shows in `project list` and the same command finishes the job.

There is no undo, no trash folder and no command that deletes one run. The design is in `docs/superpowers/specs/2026-11-22-cli-finish-design.md`.

## Why

- The CLI design lists the command, and a project cannot be removed today except by hand in the database and the folder.
- A benchmark app is a project too, so a delete also removes its score history. Showing the counts and asking for the name guards against that by mistake.
- With the rows deleted first, a crash would leave a folder that `project create` refuses and that no command removes.
