# 0038. Bundled flows run one pass by default

- Status: accepted
- Date: 2026-11-20
- Issue: #145
- Decided by: the user on 2026-11-20

## Decision

The bundled `detect` and `scan` flows no longer set `repeat: 2` on the `vulnerabilities` node, so a run without `--repeat` is one pass. More passes are chosen with `--repeat N` (0037) or with `repeat: N` in a flow file. The `repeat` field and the merge rule of 0031 stay as they are. This replaces 0031.

## Why

- The user decided that a run without the option is one pass.
- Known when deciding: one pass on `gpt-6-luna` scored recall 72.2%, precision 57.9% and F3 0.705 (9 dev apps, 3 runs each, OpenAI API). Two passes on `gpt-6-luna` were never measured.
- On `gpt-5.6-luna` two passes had raised recall from 69.0% to about 75% and lowered precision from 70.5% to about 62%, at 1.3 times the cost of one pass (0031).
