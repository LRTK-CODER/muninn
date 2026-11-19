# Authentication answer format, version 1

The format of the vulnerability answers is in `VULNERABILITIES.md`. The format of the authorization
answers is the last section of this file.

This describes the answer files that muninn's benchmark scores against. It is copied from the
public description in the OML project (`tests/auth_answers.py` and the README next to its answer
files). Development agents read this file and the fake sample under this folder. They do not read
the real answers in `benchmarks/dev` or `benchmarks/holdout`.

## Layout

The benchmark reads `<data root>/<set>/answers/*.json`. The data root defaults to the repository's
`benchmarks/`. Tests pass `tests/data/benchmark/` instead. `<set>` is `dev` or `holdout`.

```
<data root>/
├── dev/
│   ├── answers/<case>.json
│   └── PROVENANCE.json
└── holdout/
    └── answers/<case>.json
```

One file is one service. The case id is the file name without `.json`. A run is matched to a case
when the run's project name equals the case id.

`tests/data/benchmark/sources/fakeshop/` is a small source tree for the fake answer
`dev/answers/fakeshop.json`. Its content hash is pinned in that answer's `snapshot`.

## File keys

Other keys are rejected. `cell` is optional.

| Key | Meaning |
|---|---|
| `format_version` | `1` |
| `project`, `service` | Project and service name |
| `cell` | Language and framework cell, lower-case letters, digits, and `_` |
| `origin` | `repository` (URL or null), `commit` (40 hex characters or null), `path` (service root inside the repository, empty for the root) |
| `snapshot` | `kind` and `value`. `kind` is `content-sha256` (64 hex characters) or `commit` (40 hex characters) |
| `endpoints` | Non-empty list. No two entries share an endpoint key (see Scoring) |

## Endpoint keys

Other keys are rejected, except the optional `weak_auth`.

| Key | Meaning |
|---|---|
| `method`, `path` | Upper-case HTTP method and the path as the route list wrote it |
| `status` | One of the five values below |
| `evidence` | Non-empty list of `file` (relative to the service root), `line`, `kind` |
| `sensitivity_note`, `note` | Text or null |
| `labeled_by` | Who labeled it |
| `is_confirmed` | True once the owner or a delegate confirmed the evidence. `undecided` is never confirmed |
| `weak_auth` | Optional. `{"file", "line", "is_confirmed"}` or null |

`evidence.kind` is one of `auth_check`, `public_declaration`, `route`, `network_location_check`,
`other`.

## Status values and muninn's access

| `status` | Meaning | muninn `access` |
|---|---|---|
| `authenticated` | A request without credentials is rejected | `authenticated` |
| `explicit_public` | The code, config, or spec declares it public | `public` |
| `no_check_found` | No check and no public declaration | `public` |
| `unknown` | The copy alone cannot decide | `unknown` |
| `undecided` | A person has not decided | left out of scoring |

## Scoring

The benchmark scores the last node, in flow order, whose result has the schema `endpoint-auth/1`.
A run counts only if no conversation in it has a line with role `user`.

Endpoints match on the upper-cased method and the normalized path. Normalization keeps a single
leading slash, drops the query string, a trailing slash, and repeated slashes, and writes every
path parameter (`{id}`, `:id`, `<id>`, `<int:id>`) as `{}`, also a `{name}` parameter inside a
segment (`/reports/{year}.json` is `/reports/{}.json`). The key is `muninn.core.results.endpoint_key`.

For each answer endpoint that is not `undecided`, one outcome applies.

| Outcome | When |
|---|---|
| correct | muninn's access equals the answer's access, including `unknown` against `unknown` |
| unknown | muninn said `unknown` and the answer is not `unknown` |
| false public | muninn said `public` and the answer is `authenticated` or `unknown` |
| false authenticated | muninn said `authenticated` and the answer is `public` or `unknown` |

An answer endpoint that muninn did not list counts as missing. An endpoint that only muninn listed
counts as extra. If muninn lists the same endpoint twice with different access, it counts as `unknown`.

- Recall: answer endpoints that are public, and muninn called public, over all answer endpoints that are public.
- Precision: those same caught endpoints over everything muninn called public among the answer endpoints.
- Unknown: the number of endpoints in the unknown outcome.

# Authorization answers, format version 1

These answer which endpoints require login but lack a permission, role, ownership, or tenant
check. They are separate from the authentication answers above.

## Layout

The benchmark reads `<data root>/<set>/authorization/*.json`. A set with no `authorization/` folder
has no authorization cases. `<set>` is `dev` or `holdout`.

```
<data root>/
├── dev/
│   └── authorization/<case>.json
└── holdout/
    └── authorization/<case>.json
```

One file is one service. The case id is the file name without `.json`, under the same rule as the
authentication cases. `dev/authorization/fakeshop.json` goes with the same fake source tree as
`dev/answers/fakeshop.json` and pins the same `snapshot`.

## File keys

Other keys are rejected. `cell` is optional. All keys except `endpoints` mean what they mean in the
authentication answer file.

| Key | Meaning |
|---|---|
| `format_version` | `1` |
| `project`, `service` | Project and service name |
| `cell` | Language and framework cell, lower-case letters, digits, and `_` |
| `origin` | `repository`, `commit`, `path` |
| `snapshot` | `kind` and `value`, `content-sha256` or `commit` |
| `endpoints` | Non-empty list. No two entries share an endpoint key (see Scoring) |

## Endpoint keys

Other keys are rejected.

| Key | Meaning |
|---|---|
| `method`, `path` | Upper-case HTTP method the scanner accepts (the nine in `muninn.core.checks.HTTP_METHODS`, so `CONNECT` and `TRACE` too) and the path as the app serves it, router prefix included |
| `verdict` | `vulnerable` or `protected` |
| `evidence` | Non-empty list of `file` (relative to the service root) and `line` |
| `note` | Text or null |

## Verdict values

| `verdict` | Meaning |
|---|---|
| `vulnerable` | A logged-in user can reach it without the permission, role, ownership, or tenant check it needs |
| `protected` | The check is there |

## Scoring

The scorer takes the endpoints muninn claims lack an authorization check, and every endpoint muninn
listed. Endpoints match on `muninn.core.results.endpoint_key`, the same key the product gives the
endpoints of its results. That is the upper-cased method and the path with the query string, a
trailing slash, and repeated slashes removed, and every path parameter written `{}` whatever its
name or spelling (`{id}`, `:id`, `<int:id>`), also a parameter inside a segment: `/reports/{year}.json`
and `/reports/{name}.json` are one endpoint. The authentication scorer keys endpoints the same way.

For each answer endpoint, one outcome applies.

| Outcome | When |
|---|---|
| caught | The answer is `vulnerable` and muninn claims the endpoint |
| missed | The answer is `vulnerable` and muninn does not claim it, listed or not |
| false alarm | The answer is `protected` and muninn claims the endpoint |
| protected kept | The answer is `protected` and muninn does not claim it |

Two more counts sit beside these. They do not change the outcomes above.

- Not listed: answer endpoints, of either verdict, that muninn did not list.
- Outside: endpoints muninn claims that are not in the answers. They are counted and not scored.

Recall is caught over the answers that are `vulnerable`. Precision is caught over caught plus false
alarms. A ratio with a zero denominator is not a number. Counts of several cases add field by field.
