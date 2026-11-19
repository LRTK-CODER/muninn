# 0039. Put back the passing entries a review answer leaves out

- Status: accepted
- Date: 2026-11-20
- Issue: #152
- Decided by: Claude, under the owner's instruction of 2026-11-20 to continue automatically. The owner did not review this text and can overrule it.

## Decision

When a review answer leaves out entries of the kept answer that had passed the checks, muninn puts them back before it checks the answer. An entry is the same entry by the identity its result type names: the method and path with placeholder names erased for `endpoints` and `endpoint-auth`, the file, line and CWE of the location for `findings`, the finding number for `finding-reports`, and the whole entry for any other result. The rule of 0016 stays: muninn keeps the result with the fewest issues.

## Why

- In three stored runs a one-entry answer replaced a full one (400, 71 and 88 entries), and the run succeeded with no issue left. Later nodes only judge what the result lists.
- A rule that compared sizes was tried first. A cross review found three cases it got wrong, and it kept a result with more issues, which 0016 does not allow.
- The review message already tells the model to keep the entries that passed as they are.
