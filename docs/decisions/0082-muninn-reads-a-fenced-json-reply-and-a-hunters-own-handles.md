# 0082. muninn reads a fenced JSON reply and a hunter's own unit handles

- Status: accepted
- Date: 2026-12-02
- Issue: #350
- Decided by: Claude, after the owner said on 2026-12-02 to go ahead with the cost fixes of issue 350. The owner has not read this text.

## Decision

A sub-agent's reply that is exactly one code fence, untagged or tagged json, around one JSON value is read as that JSON, cut from the reply as it was written. This holds for every sub-agent. In a hunter's reply, a `coverage_id` that is the handle of a unit given to that hunter is read as that unit's coverage ID. Neither is sent back any more.

## Why

- In run `20261201-232420-2eb9`, muninn sent 26 final replies back, each a rewrite of a 10k to 25k-character object: about $1.76 of output and $0.44 of cache writes.
- Six of them were one JSON object inside a ```` ```json ```` fence. Most of the others named the hunter's own units by handle, as the main agent's prompt told it to.
- Handles are muninn's own names for units, and the main agent's ledger tools already accept them.
