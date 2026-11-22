# 0048. Chat with a finished node in a new run

- Status: accepted
- Date: 2026-11-22
- Issue: #86
- Decided by: Claude. The user said on 2026-11-22 to go on with the next work in the automatic order, with a spending cap of 0 dollars. Claude chose #86: of the roadmap items that need no paid run, the web screens wait for the research of #9. The user decided in the design draft (5.4) that a finished agent node can be asked or told something in its own session, that only the nodes after it run again, and that a run with a human message is not marked but is left out of benchmark scores. The user has not read this text.

## Decision

`muninn node chat <run> <node> --message <text>` makes a new run, as `run rerun` does (0020). The nodes before `<node>` are copied. The conversation of `<node>` is copied and continued with the user's message, stored with the role `user`, and the model's answer. By default the result of `<node>` and the nodes after it are copied unchanged, so a question costs one exchange. With `--update` muninn asks the node for its result again in the same session, with the usual checks (0016), and the nodes after it run again. The old run never changes. The command takes `--budget` (0046).

A tool call that has no stored output gets a closing output before the user's message. Chat is refused for a tool node, a node that did not succeed, a node that ran more than one pass or writes its result in parts, and a run that is in progress.

The design is in `docs/superpowers/specs/2026-11-22-node-chat-design.md`.

## Why

- Writing into the old run would take a benchmark run out of the scores as soon as someone asked it a question, and an updated result would replace the one that was scored.
- An answer that is shown and not stored cannot be followed up, and the user decided that the node's session continues.
- A question must not rerun later nodes, because that costs money for nothing. So updating the result is asked for with a flag.
- A spike on the Codex subscription path showed that a rebuilt conversation is accepted only when the call of the final structured answer has an output. Two calls, one refused and one answered in context. The API paths were not tried.
