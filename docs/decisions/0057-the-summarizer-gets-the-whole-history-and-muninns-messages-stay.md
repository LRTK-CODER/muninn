# 0057. The summarizer gets the whole history, and muninn's first and latest message stay word for word

- Status: accepted
- Date: 2026-11-26
- Issue: #262
- Decided by: Claude, under the standing rule to proceed without asking. The user has not read this text.

## Decision

The audit engine gives the summarizer every message it replaces, with no cut to the last 4,000 tokens (`trim_tokens_to_summarize=None`).

After a summary the conversation holds, in this order: the first human message, the summary, the latest human message when it is not the first and not among the kept messages, and the kept messages. The two human messages are the original text, character for character. The summarizer still reads them.

No summary is made when it could replace only those two messages, and a summary that is not shorter than the messages it replaces is not used. When the provider refuses the summary prompt for the context limit, the messages it would have replaced are dropped, and a line that says so stands where the summary would. Any other failure of a summary call ends the conversation, as a failed call of the agent does.

The trigger (about 100,000 tokens) and the number of kept messages (20) stay as they were. The first message, the latest and the kept messages are never shortened.

## Why

- With LangChain's default cut, every summary line of three real runs was the fallback text "Previous conversation was too long to summarize." No summary call was made, and the task was dropped with the rest (#262).
- A real summary is not enough for the task. A summary written by a weak model can lose its rules, and the user said on 2026-11-25 that the tool should make a run work with a weak model.
- muninn's latest message is the instruction the agent is working on, such as a correction that lists units. It can lie before the kept messages when the agent works on it for many steps.
- The cases of the third paragraph came from two Codex reviews of the fix. Each was reproduced with a test: a summary that replaced only the task added a model call and a message, a summary could be longer than the short messages it replaced, and a refused summary prompt ended a conversation that went on before the fix.
