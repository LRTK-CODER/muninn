# 0072. A reply the provider declined stops its conversation

- Status: accepted
- Date: 2026-11-30
- Issue: #351
- Decided by: Claude, in the delegated run of 2026-11-30. The issue asks for this decision. The user has not read this text.

## Decision

When the Anthropic API declines a call, which is an HTTP 200 with `stop_reason: refusal`, muninn's Anthropic adapter raises `ModelDeclinedError`. It is a `ModelCallError` that carries the reply. The call is not tried again, and the conversation it belongs to stops.

- A flow node whose call was declined fails with that error.
- A sub-agent of an audit whose call was declined ends as failed. The main agent is told, and the units that sub-agent held are planned again.
- A declined call of the main agent of an audit fails the node, as any other failed call of the main agent does.

The conversation's record keeps the declined reply as an assistant line with a `declined` entry. The entry holds the category and the explanation the API gave, each `null` when it gave none, and says whether the agent's call or the summarizer's was declined. The usage the reply reports is counted like that of any reply.

muninn does not send the declined conversation again, does not go on with the empty reply, and does not ask the API to answer with a fallback model.

## Why

- Until now a declined reply was an assistant message with no text, and muninn went on. In a probe with muninn's Anthropic client against a local stand-in for the API, the first call of the first node of the demo flow was declined. The node never used a tool and ended as succeeded. For a tool that looks for vulnerabilities, a result nobody worked for that reads as "nothing found" is worse than a failed run.
- Anthropic's guide says to branch on the stop reason before reading the content, to surface a refusal, and not to retry it with the same prompt.
- Whether a declined call is billed depends on its category. The spending book must not count too little, so the reported usage is counted.

## What it costs

- One declined call of the main agent ends an audit with no result, like any failed call there (#348).
- A sub-agent whose call was declined is not started again by muninn. The main agent decides what to do with the units that are planned again.
- The server-side fallback of the Anthropic API could let another model answer a declined call. It changes which model answers and what a call costs, so it is left for the user to decide.
- Only the Anthropic adapter raises this error. A refusal of an OpenAI model is handled as before.
