# 0052. Build the audit engine from `create_agent` and muninn's own tools

- Status: accepted
- Date: 2026-11-24
- Issue: #203
- Decided by: Claude. The user said on 2026-11-24 to build the "Audit flow" milestone to the end without asking. Decision 0051 left the engine open until a spike. The user has not read this text.

## Decision

The engine of the `audit` flow is LangChain's `create_agent`, one for the main agent and one for each sub-agent, with tools that muninn writes itself. `deepagents` is not adopted. muninn gains one dependency, `langchain`.

- The file tools sit on muninn's `SourceSandbox`. They know three roots: `/target` and `/skills/<name>` read-only, `/output` writable by the main agent. A path that names none of the three is refused.
- muninn's own tool starts a sub-agent on a thread, under a limit, and appends the attached text to the prompt.
- One callback sees every model call of a run: the main agent, the sub-agents and the summarizer. The record of usage and the spending cap are taken there, not from the conversation messages.
- Long conversations are shortened by LangChain's `SummarizationMiddleware`. It removes old messages from the agent's state and writes no file, so the run record is the only place that keeps them.

The engine stays behind the one port of 0051. To go back, write a `deepagents` adapter for that port. The spike code of both routes is in `.audit/audit-flow/spike/` (local).

## Why

- With the documented permission rules of `deepagents` 0.7.41, a write to `/target/.git/config` and to `/skills/security-audit/.x` reached the disk. Its matcher skips names that start with a dot, and a path that matches no rule is allowed. The rules held only after the parts that enforce them were replaced. muninn's own path check refused all 48 cases of the spike, and the disk showed no write outside the output folder.
- With `create_agent` the model received exactly muninn's six tools for the main agent and three for a sub-agent, and exactly muninn's prompt. With `deepagents` the file tools and a section of the main prompt came from the library, and which defaults apply depends on how it classifies the model.
- The code muninn must write is the same on both routes: the tool that starts a sub-agent, the limit, the callback. On both routes the usage of a summarization call is in no conversation message.
- Adding `langchain` adds one package to the lock and changes no version, and the five checks pass on main with it. `deepagents` added 13 packages and raised four pins.
- `codex:gpt-6-luna` ran as the main agent and as a sub-agent on both routes, with two sub-agents at once. That took 15 real calls on the Codex subscription and no API spending.

## Not shown by the spike

- A long run with the real skill. Every real run was a few calls on a three-file fixture.
- A summarization call on the real model.
- A cap that falls on a summarization call is retried three times by the middleware before the error surfaces. No request is sent, but the engine must stop it.
- Starting a stopped main agent again from its checkpoint. Decision 0051 already starts a stopped node from its beginning.
