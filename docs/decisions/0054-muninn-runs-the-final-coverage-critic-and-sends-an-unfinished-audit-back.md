# 0054. muninn runs the final coverage critic and sends an unfinished audit back

- Status: accepted
- Date: 2026-11-25
- Issue: #199
- Decided by: The direction is the user's. On 2026-11-25 the user said that a tool should make a run work even with a weak model. Claude decided the way and the numbers. The user has not read this text.

## Decision

The `audit` flow keeps its shape from decision 0051: a main agent that starts sub-agents freely. muninn now checks more before it accepts `complete`. This replaces the sentence of the first design that muninn does not enforce the phases of the skill.

- **muninn runs the final coverage critic itself.** After the main agent stops as `complete`, muninn starts a critic sub-agent with the skill's own critic section attached. When the critic names missing units or units to reassign, muninn sends that reply back to the main agent with the steps to take. This repeats up to `critic_rounds` times, a field of the audit node (2 in the bundled flow, 0 turns it off).
- **An audit that is still not clean ends as `incomplete`.** After the last round muninn tells the main agent to end with the reason `coverage_critic_not_clean`. A run that still says `complete` fails. A critic reply that cannot be read twice also fails the node.
- **A ledger unit must name a sub-agent that muninn started.** `spawn_subagent` takes an `agent_id`, and the check refuses a ledger whose units name an agent that was never started.

muninn does not take over the order of the hunt. That is the next step if these checks do not make a weak model go further.

## Why

- In the second runs of 2026-11-25 `gpt-6-luna` put 1 of 14 VAmPI routes in the ledger, got a critic reply that named the other 13, and ended as `complete`. muninn accepted it.
- In the Shynet run the ledger named `hunter1` and `hunter2`, and no sub-agent had a hunter task.
- The default flows work on the same model because muninn holds the order and each node has a narrow task. The critic's reply turns "audit the rest" into such a narrow task.

Design: `docs/superpowers/specs/2026-11-25-audit-gates-design.md`.
