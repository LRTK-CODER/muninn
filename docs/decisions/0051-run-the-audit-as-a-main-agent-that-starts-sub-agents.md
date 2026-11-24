# 0051. Run the audit as a main agent that starts sub-agents itself

- Status: accepted
- Date: 2026-11-24
- Issue: #199
- Decided by: the user said on 2026-11-24 that muninn is the management tool, and that a diagnostic main agent in it should create sub-agents freely to run the diagnosis, as Claude Code does. The user then asked whether LangGraph could build this. Claude read that as the direction to build it on LangGraph; the user did not say so in those words. Claude decided the rest under the automatic progress rule. The user has not read this text.

## Decision

The `audit` flow is one main agent, built on LangGraph, that reads the bundled Cloudflare security-audit skill and runs its six phases itself. It starts sub-agents through a tool, as many as it judges it needs, and writes the skill's files into the run's output folder. A sub-agent is a fresh conversation that only reads, returns only its result and cannot start another. The tool that starts one can attach files, which muninn appends to the prompt unchanged.

muninn manages the run. It bundles the skill folder unchanged. It shows the agents three folders: the source and the skill read-only, the output folder writable. It records every conversation with its usage and cost, applies the spending cap and a limit on sub-agents at once, and checks the finished ledger and findings with the skill's own validators. A result that still fails after two rounds back to the main agent fails the node. A stopped node starts again from its beginning. The agents get no shell and no target code runs, so by the skill's own rule every lead stays `needs_validation`.

The runner calls the agent engine through one port. `deepagents` is the first candidate for the engine and is confirmed by a spike before it is adopted (#203). If it does not hold, the same shape is built from LangChain's `create_agent` and muninn's own tools.

This replaces decisions 0049 and 0050. The design is `docs/superpowers/specs/2026-11-24-audit-flow-design.md`.

## Why

- The skill is written for a parent agent that starts sub-agents. With that shape the parent decides what the skill leaves to it: grouping units, extra reconnaissance, the profile, the number of waves. The design of 0049 had to turn those into fixed rules and differed from the skill in 16 places.
- muninn's model adapters are all LangChain chat models, so the Codex subscription and the API paths work for the main agent and the sub-agents. An engine from Claude Code would allow Claude models only.
- The cost of this shape is known: the model can skip a step of the skill, as the parent did once in the run of 2026-11-24, and the cost of a run is not known in advance. muninn answers with the record, the cap and the validators, not by forcing the steps.
- `deepagents` gives the sub-agent tool, file tools with path rules, skill loading and summarization on LangGraph. It is young, it needs small upgrades of muninn's pins, and it has open issues on sub-agent usage and on parallel file edits, so it is tried first.
