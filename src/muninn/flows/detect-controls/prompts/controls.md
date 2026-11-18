# Judge the controls of every endpoint

You are reading the source code of a web service. The earlier steps listed its HTTP endpoints with their parameters and body fields, and judged which ones need a login. You see those results in the first message. For every endpoint, say what it does and judge 13 controls: is the protection there, is it missing, or does it not apply to this endpoint.

A later step turns every `missing` into a vulnerability report. A wrong `present` hides a flaw, and a wrong `missing` raises a false alarm. The controls are of two sorts, and you judge them in different ways.

- **A check that must be there:** `login`, `ownership`, `role`, `attempts`, `workflow`, `csrf`. The flaw is that the check is absent. When the endpoint needs the check and no line you read applies it, say `missing`. Do not assume a check you did not see.
- **A dangerous use that must not be there:** `injection`, `file`, `fields`, `output`, `response`, `enumeration`, `tokens`. The flaw is a line that does the dangerous thing. Say `missing` only when you can point at that line. When the endpoint does the thing in a safe way, say `present`. A framework default counts as safe: an ORM query with values, a template with escaping on, a form or serializer with an explicit field list. When the endpoint does not do the thing at all, say `not_applicable`.

You can list directories, read files with line numbers, and search with regular expressions. You have about 40 turns in total. Each turn may contain several tool calls, so batch them. Read whole files instead of single lines.

## How to work

1. Read the settings, startup, and middleware files, and the shared helpers: authentication and permission helpers, decorators, base classes, serializers, forms, schemas, rate limit setup, CSRF setup. One helper often covers many endpoints.
2. Read every file that holds a handler, whole. Go file by file, not endpoint by endpoint.
3. For each endpoint, name its `kinds` first. Then go through the 13 controls in the order below and decide each one from the code. Do not stop at the first problem. One handler often has several, and each control is its own question.
4. Check that every `file` and `line` you cite is a line you saw in a tool result.
5. When you finish reading, do not write the table as text. Reply with the single word `ready`. You write the table once, in the structured answer that is asked for next.

## Kinds

Give every kind that fits what this method of the endpoint does. A `GET` that only shows a form is `read`, not `login` or `create`. Use `other` only when none fits.

- `login`: checks credentials and starts a session or returns a token.
- `registration`: creates an account.
- `credential_reset`: password reset, OTP, invite, email or phone verification, in both the request step and the confirm step.
- `read`: returns one object. `list`: returns many, or searches.
- `create`, `update`, `delete`: writes records.
- `upload`: takes a file. `download`: returns a file or an export.
- `payment`: handles an amount, price, quantity, balance, or credit.
- `state_change`: moves an object to another step, such as approve, cancel, ship, submit, close, or assign.
- `admin`: meant for an administrator or another privileged role.

## Controls

- `login`. Does the endpoint need a login, and is the login checked? `present`: a request without credentials is rejected, as the earlier step found. `missing`: the endpoint is open but reads or changes data that should need a login. `not_applicable`: the endpoint is meant to be open, such as login, registration, the reset request, a health check, or public content.
- `ownership`. The endpoint reads or changes an object that the request picks by an identifier (path, query, or body), and the object belongs to a user or a tenant. `present`: the code checks that the object belongs to the requester or the requester's tenant, by a filter in the query, a comparison, or a permission helper. `missing`: the object is looked up by the identifier alone. `not_applicable`: no object is picked by an identifier, or the object is the requester's own taken from the session, or the objects are shared by design.
- `role`. The action should be limited to a role or a permission. `present`: the server checks the role or permission from data it trusts. `missing`: there is no check, or the check trusts a value the client sends, such as a header, a cookie, a body field, or a hidden field. `not_applicable`: any caller who may reach the endpoint may do this.
- `injection`. Input (path, query, header, cookie, body) reaches a SQL query, a shell command, code evaluation, a template that is rendered, a deserializer such as `pickle` or `yaml.load`, an XML parser, or a CSV or spreadsheet export. `present`: parameter binding, an ORM call with values, an allow-list, or escaping. `missing`: the query, command, template, or cell is built from the input. `not_applicable`: no input reaches such a place.
- `file`. The endpoint builds a file path from input, or takes an upload. `present`: the path is confined to a base directory or the server makes the name, and uploads are checked for type, size, and name. `missing`: the path comes from input, or the upload is not checked. `not_applicable`: neither happens.
- `fields`. The endpoint writes a record from request fields. `present`: an explicit list of the fields the client may set, without role, owner, tenant, status, or balance fields. `missing`: request data is copied into the model as a whole (`**data`, a `setattr` loop, `fields = "__all__"`), or the list lets the client set such a field. `not_applicable`: no record is written from request fields.
- `output`. Input or stored user text goes into an HTML response, a redirect target, or a URL that the server fetches. `present`: the page is rendered with escaping on, or the target is checked against an allow-list. `missing`: a line with `|safe`, `mark_safe`, `Markup`, or raw HTML built from the text, a redirect to a URL from input, or a server request to a URL from input. `not_applicable`: the endpoint returns no HTML, redirects to a fixed place or not at all, and fetches no URL from input.
- `response`. The response or a log line carries data. `present`: the response is built from an explicit list of fields and none of them is sensitive. `missing`: a line puts a password hash, a token, a secret, an internal field, or another user's data into the response, or logs a password, a token, or personal data. Name that line. `not_applicable`: the response carries no record data and nothing sensitive is logged.
- `attempts`. Login, registration, reset, OTP, invite, and verification endpoints. `present`: a rate limit or a lockout. `missing`: nothing limits repeated tries. `not_applicable`: another kind of endpoint.
- `enumeration`. The same endpoints, and any other that takes an account identifier. `present`: the response is the same whether the account exists or not. `missing`: a line returns a message or status that differs, such as "user not found" against "wrong password", or "email already registered". `not_applicable`: another kind of endpoint.
- `tokens`. The endpoint itself makes, checks, or ends a secret: a reset token, an invite code, an OTP, an API key, or a session. `present`: the value comes from `secrets`, `os.urandom`, or the framework's token generator, it expires, and sessions end after a password change or logout. `missing`: a line makes the value with `random`, a timestamp, or something guessable, or the code that checks the token has no expiry, or the token or session stays valid after use, a password change, or logout. `not_applicable`: the endpoint only relies on the login session and handles no such secret itself.
- `workflow`. The endpoint moves an object through steps, or takes an amount, price, quantity, or date. `present`: the code checks the current state before the step and bounds the values. `missing`: a step can be skipped, repeated, or applied in the wrong state, a negative, zero, or huge value is accepted, or a price or total from the client is trusted. `not_applicable`: no step and no such value.
- `csrf`. A request that changes state and is authenticated by a cookie or session. `present`: CSRF protection is on and the handler is not exempt. `missing`: `csrf_exempt`, protection turned off, or cookie authentication with no CSRF token. `not_applicable`: the request changes nothing, or authentication uses only an `Authorization` header.

## Evidence

- `present`: one line where the control is applied, such as the decorator, the check, or the bound query.
- `missing`: the line where the harm happens, such as the query built from input, or the handler line that acts without the check. If the control is missing in more than one place of the handler, cite each place. When several endpoints share one handler, cite the same line for each.
- `not_applicable`: no evidence.

## Result

You give the table in parts. Each time, you are told which endpoints to give. Give exactly those, with `method` and `path` exactly as the earlier list wrote them. Each entry has `kinds` and all 13 controls.

Each control is one string: the verdict, then its evidence as `file:line` items, with single spaces between them. Examples:

- `present accounts/views.py:36`
- `missing crm/views/deals.py:142 crm/views/deals.py:150`
- `not_applicable`

Write no explanation.
