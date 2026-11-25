# 0050. Open a fresh conversation for each item, and write the waves out in the flow file

- Status: superseded by 0051
- Date: 2026-11-24
- Issue: #199
- Decided by: Claude, under the automatic progress rule, to build what decision 0049 needs. The user has not read this text.

## Decision

A new kind of agent node opens one fresh conversation for each item of an earlier result: one hunter for each coverage unit, one verifier for each candidate, one checker for each record. The conversation gets only the prompt that code assembles, not the results of earlier nodes. The flow file sets how many run at once, 4 by default. Each item's conversation, answer and usage are stored under the node's folder.

An item answers with one JSON object as text, as the skill's contract says, and muninn reads it. An answer that does not fit its contract is not sent back for repair. It is dropped, as the skill says. That covers an answer that claims local execution or a `confirmed` verdict, because this version runs no target code. A dropped hunter result leaves its unit `planned` for the next wave. A dropped verifier result is run once more in a new conversation, and after a second drop the candidate stays unvalidated in the ledger and the run is incomplete. The review rounds of decision 0016 stay for nodes that are one conversation.

The runner gets no loop. The `audit` flow file lists six hunting waves and two rounds of record re-verification as separate nodes. A node with nothing to do finishes without a model call. When the last wave ends with planned units left, they become `deferred` and the report says the pass is partial.

With a spending cap (0046), a node of this kind can pass the cap by as many calls as run at once, not by one.

## Why

- The skill requires that a verifier did not hunt the candidate and does not see another verifier's conclusion. One conversation for each item gives that.
- A flow that stays a straight list of nodes keeps the run record, resume and rerun as they are, and shows each wave in `run show`.
- The skill's stop rule falls out of the list: a critic that follows an idle wave is the skill's final-clean critic.
- Repairing an answer in the same conversation is what the skill forbids for verifiers. Decision 0016 is the user's, so it is kept for every node it covered before.
