# 0045. Delete a project with all its records, after its name is typed again

- Status: accepted
- Date: 2026-11-22
- Issue: #84
- Decided by: Claude. The user chose #84 as the next work on 2026-11-22 and said to go on without asking. The user has not read this text.

## Decision

`muninn project delete <name>` removes a project for good: its folder (the source and the run records), the score records and checkpoints of its runs, and its rows in `node_runs`, `runs` and `projects`. It first prints how many runs and score records go, then asks for the project name again. `--yes` skips that question, and with no terminal and no `--yes` nothing is deleted. It refuses while a run of the project is held by another process.

The order is checkpoints, then muninn's database rows in one transaction, then the folder. Once the rows are gone no new run can start for the project. A second run of the command finishes a delete that stopped halfway, and it also removes a folder that has no project row. A run that starts for the project at the very moment of the delete is not blocked. There is no lock for a whole project.

There is no undo, no trash folder and no command that deletes one run. The design is in `docs/superpowers/specs/2026-11-22-cli-finish-design.md`.

## Why

- The CLI design lists the command, and a project cannot be removed today except by hand in the database and the folder.
- A benchmark app is a project too, so a delete also removes its score history. Showing the counts and asking for the name guards against that by mistake.
- The rows go before the folder because a project that is still listed can get a new run while its files are being removed. A folder left behind by a crash would block `project create`, so the command also removes a folder with no row.
