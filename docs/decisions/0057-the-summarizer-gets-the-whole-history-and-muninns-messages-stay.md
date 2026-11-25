# 0057. The summarizer gets the whole history, and muninn's first and latest message stay word for word

- Status: accepted
- Date: 2026-11-26
- Issue: #262
- Decided by: Claude, under the standing rule to proceed without asking. The user has not read this text.

## Decision

The audit engine gives the summarizer every message it replaces, with no cut to the last 4,000 tokens (`trim_tokens_to_summarize=None`).

After a summary the conversation holds, in this order: the first human message, the summary, the latest human message when it is not the first and not among the kept messages, and the kept messages. The two human messages are the original text, character for character. The summarizer still reads them.

The trigger (about 100,000 tokens) and the number of kept messages (20) stay as they were.

## Why

- With LangChain's default cut, every summary line of three real runs was the fallback text "Previous conversation was too long to summarize." No summary call was made, and the task was dropped with the rest (#262).
- A real summary is not enough for the task. A summary written by a weak model can lose its rules, and the user said on 2026-11-25 that the tool should make a run work with a weak model.
- muninn's latest message is the instruction the agent is working on, such as a correction that lists units. It can lie before the kept messages when the agent works on it for many steps.
