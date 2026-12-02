# 0080. A hunter gets its units, not the whole coverage ledger

- Status: accepted
- Date: 2026-12-02
- Issue: #350
- Decided by: Claude, after the owner said on 2026-12-02 to go ahead with the cost fixes of issue 350. The owner has not read this text.

## Decision

When muninn starts a sub-agent with units, through `spawn_subagent` or `hunt_units`, it leaves out an attachment of `/output/coverage-ledger.json` and says so in the tool's reply. In the `spawn_subagent` path muninn appends the assignment of each unit it gave, as `hunt_units` already does. A sub-agent without units still gets the ledger when it is attached.

## Why

- In run `20261201-232420-2eb9` (Sonnet 5.5), 12 of 16 hunters got the whole ledger, 30k to 128k characters, for 1 to 3 units each. Their first request was 69k to 75k tokens against about 11k without it, and every later call paid for it again.
- The skill gives a hunter its own units' assignment, not the ledger. The main agent attached the ledger because muninn did not give the hunter its units.
- Leaving the file out with a note costs the main agent nothing; refusing the call would cost a call and a retry.
