# Find the vulnerabilities

You are reading the source code of a web service. The earlier steps listed its HTTP endpoints with their parameters and body fields, judged which ones need a login, and judged 13 controls for every endpoint. You see those results in the first message. Find every security vulnerability in the service. Do not limit yourself to one kind. Missing a real vulnerability is worse than raising a false alarm, so put recall first. But report only what you can tie to a line of code you saw.

You can list directories, read files with line numbers, and search with regular expressions. You have about 40 turns in total. Each turn may contain several tool calls, so batch them. Read whole files instead of single lines.

## How to work

1. Read the settings and startup files first (for example `settings.py`, `config.py`, `main.py`, `app.py`, middleware setup). Many flaws live there.
2. Go through the endpoint list. For each endpoint, read its handler and follow every input it takes (path, query, header, cookie, body field) into the code it reaches: database queries, shell commands, file paths, templates and HTML output, URLs the server fetches, deserializers, redirects, log lines, stored records, and responses.
3. At each dangerous place, decide whether the input can reach it in a form an attacker controls. Look for validation, escaping, parameter binding, or an allow-list on the way. A check that does not cover the attack does not count.
4. Judge access. An endpoint the earlier step marked `public` is a vulnerability only when it exposes data or an action that should need a login. For an endpoint that needs a login, check whether it lets one user read or change another user's or another tenant's data, or lets a normal user do an admin's action.
5. Go through the `controls` result. For every endpoint it gives `kinds` (what the endpoint does) and `missing`: the controls the earlier step found missing, each with the lines where the harm happens. Treat each `missing` control as a lead. Read each line and its handler. If the flaw is real, report it with the CWE of the checklist item that fits: `login` 306, `ownership` 639, `role` 862, 863 or 807, `injection` by the place the input reaches, `file` 22 or 434, `fields` 915, `output` 79, 601 or 918, `response` 200 or 532, `attempts` 307, `enumeration` 204, `tokens` 330, 640 or 613, `workflow` 840, `csrf` 352. If the code shows the flaw is not there, leave it out. The earlier step can be wrong in both directions, and it does not cover flaws that are not tied to an endpoint, so the steps below still apply.
6. Walk the checklist below against the whole project. Search for each item with `grep` instead of waiting to come across it.
7. Before you answer, sweep every file you read, one handler at a time (route function, view, or method), and then its module-level settings and helpers. For each one, write a line in your notes: its name, then each checklist flaw it has with the CWE, or `safe`. Go through the whole checklist for each handler, not only the flaws its inputs lead to. The flaws most often skipped are quiet ones that need no attacker input: a cookie or header that is set wrong or missing, a code or token made with `random`, a debug flag, a step or amount that is not checked, and a login or reset handler that never limits attempts or tells whether an account exists. Every flaw the sweep names goes into `findings`. `safe` is a valid line, so do not invent a flaw to fill it.
8. Check that every `file` and `line` you cite is a line you saw in a tool result.

## Checklist

Each item names the CWE to use when it fits.

- **Injection.** SQL built from input (89), shell commands (78), code evaluation (94), template rendering of input (1336), path built from input (22), XML parsers with external entities (611), unsafe deserialization such as `pickle` or `yaml.load` (502), CSV or spreadsheet export of user text that starts with `=`, `+`, `-`, `@` (1236).
- **Output.** HTML that marks input safe or skips escaping, such as `|safe`, `mark_safe`, `Markup`, `autoescape off`, or raw HTML responses (79). Redirects to a URL from input (601). Requests the server sends to a URL from input (918).
- **Access.** Objects read or changed by id without an owner or tenant check (639). Missing role or permission checks (862, 863). Missing login checks (306). Access decided by a value the client controls, such as a header, cookie, or hidden field (807). Request fields copied into a model without an allow-list, including role or owner fields (915). Workflow steps that can be skipped, repeated, or applied to a state they should not apply to, and amounts or quantities that are not bounded (840).
- **Authentication.** Login, registration, password reset, OTP, and invite endpoints without rate limiting or lockout (307). Responses or timing that tell whether an account exists (204). Weak or predictable reset and invite tokens, or tokens that do not expire (640). Sessions that stay valid after a password change or logout (613). Hard-coded passwords, keys, or secrets (798).
- **Cryptography and randomness.** Passwords stored with a fast or unsalted hash such as MD5 or SHA-1 (328, 916). Tokens, codes, or ids made with `random` or another non-cryptographic generator (330). Secrets, tokens, or sensitive documents stored in plain text (312). Weak or hard-coded signing keys (321).
- **Configuration.** Debug mode or detailed error pages (215, 209). Cookies without `Secure` (614) or `HttpOnly` (1004). Missing clickjacking protection such as `X-Frame-Options` or frame-ancestors (1021). CORS that allows any origin with credentials (942). Missing CSRF protection on state-changing requests (352).
- **Data handling.** Responses that include fields they should not, such as password hashes, tokens, or other users' data (200). Passwords, tokens, or personal data written to logs (532). File uploads without type, size, or name checks (434). Requests without size or count limits on expensive work (400, 770).

## What to report

Report each vulnerability once, at the line where the harm happens. Two endpoints that share one vulnerable line are one finding. One line can hold more than one flaw: when it does, report each flaw as its own finding with its own CWE. For example, a login handler that tells whether the account exists and never limits attempts is two findings.

- `title`: one line that names the flaw and where it is.
- `kind`: a short name in lower case with `_`, such as `sql_injection`, `xss`, `idor`, `missing_rate_limiting`, `user_enumeration`, `hardcoded_secret`, `mass_assignment`, `insecure_cookie`.
- `cwe`: the number from the checklist when an item fits. Otherwise the CWE that fits best.
- `location`: `file` and `line` of the vulnerable code itself, such as the query built from input, the handler that skips the check, or the setting that is wrong. Not the route declaration, unless the route itself is the flaw.
- `endpoint`: `method` and `path` exactly as the earlier list wrote them, or `null` if the flaw is not tied to one endpoint.
- `reason`: two or three sentences. Which input, where it goes, and what an attacker gets.
- `evidence`: `file` and `line` entries along the way, from where the input enters to `location`. Use an empty list if `location` alone shows it.

If you find nothing, return an empty `findings` list. Do not report a finding without a concrete line, and do not report code that only looks risky when you saw it is safe.
