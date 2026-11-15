# 0016. Check agent results in code and send the issues back to the node

- Status: accepted
- Date: 2026-11-16
- Issue: #50
- Decided by: the user on 2026-11-16

## Decision

The schema constraint stays. On top of it, muninn checks each agent node result in code and sends the failed checks back to the same node for review, for at most 2 rounds. A result that does not fit the schema goes back the same way. If no result fits the schema after the last round, the node fails. If a result fits but issues remain, muninn keeps the result with the fewest issues, does not fail the node, and passes the issues to later nodes with the earlier results.

The review messages have role `muninn` in `conversation.jsonl`. This extends the run record in 0006: a node folder holds `issues.json`, a list of `{"where", "message"}` entries, only when issues remain. Resume does not rerun a node because it has `issues.json`.

The first checks:

- `endpoints/2`: one upper-case HTTP method per entry, OpenAPI path notation (`{name}`), no repeated method and path, each `{name}` in the path matches an `in: path` parameter and the reverse, and every evidence file exists in the source with the line inside it.
- `endpoint-auth/1`: evidence file and line, no repeated method and path, and every endpoint of the earlier `endpoints` result is present.

## Why

- The schema constraint holds structure and enums. It does not hold rules across fields or whether evidence exists, and constraining the string shape damaged values (`{int_user_id}`).
- In the #50 experiment, one review round fixed all 28 notation failures and all 20 planted defects, and kept the values.
- The next node needs a result to work on, so remaining issues are recorded instead of failing the node.
