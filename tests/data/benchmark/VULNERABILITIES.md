# Vulnerability answer format

This describes the answer files that muninn scores vulnerability findings against. They are RealVuln
ground-truth files (Apache-2.0), copied byte for byte.
Development agents read this file and the fake sample under this folder. They do not read the real
answers in `benchmarks/dev` or `benchmarks/holdout`.

## Layout

The benchmark reads `<data root>/<set>/vulnerabilities/*.json`, next to `<set>/answers/` (see
`FORMAT.md`). `<set>` is `dev` or `holdout`. `PROVENANCE.json` in the same folder records the
RealVuln commit, the sha256 of each file, and entry counts. It is not an answer.

One file is one app. The case id is the file name without `.json`. A run is matched to a case when
the run's project name equals the case id. A case id may also have an authentication answer; the two
kinds are scored separately.

`dev/vulnerabilities/fakeshop.json` is a fake answer for `sources/fakeshop/`. Its `repo_url` and
`commit_sha` are null, so `muninn bench fetch` has nothing to fetch for it.

## File keys

Unknown keys are ignored, because RealVuln adds fields over time. A missing key below is an error.

| Key | Meaning |
|---|---|
| `repo_id` | The app's name |
| `repo_url` | Repository URL, or null |
| `commit_sha` | 40 hex characters, or null. The commit the answers were made for |
| `authorship_model` | The model that wrote the app, or null for human-written apps. Optional |
| `findings` | List of entries |

## Entry keys

| Key | Meaning |
|---|---|
| `id` | Entry id. Required |
| `is_vulnerable` | True for a vulnerability, false for safe code that looks suspicious (a trap). Required |
| `acceptable_cwes` | CWE strings such as `"CWE-89"`. Required |
| `file` | Path relative to the repository root. Required |
| `location` | `start_line` and `end_line`, each optional. Optional |
| `acceptable_locations` | Optional list of `file` (required), `start_line`, `end_line` |
| `scoring` | `"scored"` (default) or `"non_scoring"`. Any other value is an error |
| `primary_cwe`, `vulnerability_class` | Shown when listing misses. Optional |

## Scoring

The benchmark scores the last node, in flow order, whose result has the schema `findings/1`. A run
counts only if it is not running and no conversation in it has a line with role `user`. The newest
such run of the project is scored. The source snapshot is not checked.

Paths are normalized before comparing: backslashes become slashes, leading `./` is removed
repeatedly, then leading `/` is removed. A finding's CWE `n` is compared as `"CWE-n"`.

Findings are taken in the order muninn lists them. A finding matches a scored entry that is not yet
matched when all three hold.

- The file equals the entry's `file`, or the `file` of one of its `acceptable_locations`.
- The CWE is in the entry's `acceptable_cwes`.
- The finding's line is within the location's range plus or minus 10 lines. A location with only
  `start_line` counts as the single line `start_line`. A location with no `start_line` accepts any
  line of that file.

If several entries match, the first with `is_vulnerable` true wins, else the first entry. An entry
matches at most one finding.

| Outcome | When |
|---|---|
| TP | The finding matched an entry with `is_vulnerable` true |
| FP, trap | The finding matched an entry with `is_vulnerable` false |
| FP, unlisted | The finding matched no scored entry and no non-scoring entry |
| withheld | The finding matched no scored entry, but its file and line are within a non-scoring entry's locations. The CWE is not compared. Not counted |
| FN | A scored entry with `is_vulnerable` true that no finding matched |
| TN | A scored entry with `is_vulnerable` false that no finding matched |

Non-scoring entries take no part in matching and are never counted.

- Recall is TP / (TP + FN). Precision is TP / (TP + FP). Both are undefined when the denominator is 0.
- F3 is 10PR / (9P + R), computed as 10 TP / (10 TP + 9 FN + FP). It is 0 when nothing matched and
  undefined only when TP, FN, and FP are all 0.
- Totals add the counts of every case first and compute the ratios after that.
