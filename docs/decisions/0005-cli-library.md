# 0005. Typer + Rich for the CLI

- Status: accepted
- Date: 2026-11-14
- Issue: #10

## Decision

Build the CLI with Typer and Rich. Pin Typer in `uv.lock`, and upgrade it only on purpose. A bare command group such as `muninn project` lists its actions and exits 2. When stdout is not a terminal, as in CI, the progress view prints one plain line per node.

## Why

- Typer met every criterion in #10. Noun-verb groups work, `mypy --strict` reports 0 errors with no config, it runs on Python 3.13 with uv, and `CliRunner` tests pass.
- Rich drew the live per-node progress view in a terminal. When piped, it printed plain lines with no ANSI escapes.
- Typer is pre-1.0 and releases often, so the pin keeps upgrades deliberate.
- A bare group is an incomplete command, so exit code 2 marks it as an error. `git` and `gh` do the same.
