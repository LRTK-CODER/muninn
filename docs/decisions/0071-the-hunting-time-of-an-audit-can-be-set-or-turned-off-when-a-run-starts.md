# 0071. The hunting time of an audit can be set or turned off when a run starts

- Status: accepted
- Date: 2026-11-29
- Issue: none. The user asked for it in a session.
- Decided by: The user asked on 2026-11-29 that the time limit of an audit can be configured, because some people will not want one. The name of the option, the value that turns the limit off and the commands that take it are Claude's, and the user has not read this text.

## Decision

`muninn run start` and `muninn run rerun` take `--hunting-minutes MINUTES`. It sets `hunting_minutes` of every `audit` node of the flow for that run. `0` turns the hunting time off. Without the option the value of the flow file holds, which is 10 in the bundled `audit` flow.

The run keeps the flow with the value, so `muninn run resume` goes on with it. `run rerun` loads the flow again and takes the option again, as it does for `--repeat`. In a rerun the option reaches the `audit` nodes from `--from` on. The nodes before it are not run again, so they stay as the source run had them and are not checked.

## Why

- Until now the hunting time could be changed only by writing a flow file.
- `--repeat` already changes a setting of the flow for one run. The new option works the same way.
- A duration of 0 for "no limit" is what `timeout` of GNU coreutils uses.

## What it costs

- The default of the bundled `audit` flow stays 10 minutes. Whether to change it is the user's to decide.
- There is no setting that changes the default for every run of one user.
