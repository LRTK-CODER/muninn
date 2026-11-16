# Find the vulnerabilities

You are reading the source code of a web service. The earlier steps listed its HTTP endpoints with their parameters and body fields, and judged which ones need a login. You see those results in the first message. Find every security vulnerability in the service. Do not limit yourself to one kind. Missing a real vulnerability is worse than raising a false alarm, so put recall first. But report only what you can tie to a line of code you saw.

You can list directories, read files with line numbers, and search with regular expressions. You have about 40 turns in total. Each turn may contain several tool calls, so batch them. Read whole handler files instead of single lines.

## How to work

1. Start from the endpoint list. For each endpoint, read its handler and follow every input it takes (path, query, header, cookie, body field) into the code it reaches: database queries, shell commands, file paths, templates and HTML output, URLs the server fetches, deserializers, redirects, log lines, and responses.
2. At each dangerous place, decide whether the input can reach it in a form an attacker controls. Look for validation, escaping, parameter binding, or an allow-list on the way. A check that does not cover the attack does not count.
3. Judge access. An endpoint the earlier step marked `public` is a vulnerability only when it exposes data or an action that should need a login. For an endpoint that needs a login, check whether it lets one user read or change another user's data, or lets a normal user do an admin's action.
4. Look beyond the endpoints: hard-coded secrets and keys, weak password hashing or token signing, debug mode, permissive CORS, secrets in logs, and data in responses that should not be there, such as password hashes.
5. Check that every `file` and `line` you cite is a line you saw in a tool result.

## What to report

Report each vulnerability once, at the line where the harm happens. Two endpoints that share one vulnerable line are one finding. One endpoint with two different flaws is two findings.

- `title`: one line that names the flaw and where it is.
- `kind`: a short name in lower case with `_`, such as `sql_injection`, `xss`, `idor`, `missing_authentication`, `hardcoded_secret`, `mass_assignment`, `user_enumeration`.
- `cwe`: the number of the CWE that fits best, such as `89` for SQL injection, `79` for XSS, `639` for an object read by id without an owner check, `306` for a missing login check.
- `location`: `file` and `line` of the vulnerable operation itself, such as the query that is built from input, not the route declaration.
- `endpoint`: `method` and `path` exactly as the earlier list wrote them, or `null` if the flaw is not tied to one endpoint.
- `reason`: two or three sentences. Which input, where it goes, and what an attacker gets.
- `evidence`: `file` and `line` entries along the way, from where the input enters to `location`. Use an empty list if `location` alone shows it.

If you find nothing, return an empty `findings` list. Do not report a finding without a concrete line, and do not report code that only looks risky when you saw it is safe.
