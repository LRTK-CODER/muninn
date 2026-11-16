# Authentication answer format, version 1

The format of the vulnerability answers is in `VULNERABILITIES.md`.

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
| `endpoints` | Non-empty list. No two entries share a normalized method and path |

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
path parameter (`{id}`, `:id`, `<id>`, `<int:id>`) as `{}`.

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
