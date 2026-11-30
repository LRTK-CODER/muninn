# 0075. hunt_units defers the unit of a hunter the API declined

- Status: accepted
- Date: 2026-11-30
- Issue: #357
- Decided by: Claude, in the delegated run of 2026-11-30. The issue left open what happens to the unit. The user has not read this text.

## Decision

When the API declines the call of a hunter that `hunt_units` started, muninn defers the hunter's unit and writes the decline into the unit as the reason. It does not plan the unit again. The reply of `hunt_units` names that hunter as declined, and its advice to call the tool again is given only for hunters that failed in another way.

`verify_candidates` and `verify_records` name a verifier the API declined as declined, and leave its fingerprint out of the list for a fresh verifier.

A sub-agent that the main agent started with `spawn_subagent` is as decision 0072 says: its units are planned again, and the main agent decides.

## Why

- `hunt_units` starts a hunter for every planned unit and builds the hunter's task from the unit. A unit that is planned again gets the same task with the next call. Decision 0072 says that muninn does not send a declined conversation again.
- A planned unit is open work, and muninn sends the main agent back to finish open work. A declined unit that stays planned is asked for again by muninn itself.
- With `spawn_subagent` the main agent writes the task and can change it. With `hunt_units` it cannot.

## What it costs

- An audit can end with a unit that no hunter examined. The unit says why, and the main agent can plan it again with `update_unit`.
- The main agent can still name the fingerprint of a declined verifier in a new call of the tool. muninn does not refuse that call.
