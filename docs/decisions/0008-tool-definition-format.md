# 0008. Tool definition: one YAML file per tool, argv with a source placeholder

- Status: accepted
- Date: 2026-11-15
- Issue: #16
- Decided by: Claude, delegated by the user on 2026-11-14

## Decision

A tool definition is one YAML file per tool. muninn loads it into a Pydantic model that rejects unknown keys. Bundled tools use the same format:

```yaml
name: semgrep
image: semgrep/semgrep:1.185.0@sha256:67518c174185a2043fdbed16c70631b79209499b3671178e7194379b48295a0d
network: true
run: [semgrep, scan, --config, p/default, --json, "{source}"]
output: stdout-json
```

| Key | Meaning |
|---|---|
| `name` | Name that a flow's tool node uses (0007) |
| `image` | Docker image with a tag and a digest. If `image` is absent, muninn runs `run` as a local command from `PATH`. |
| `run` | Argument list. muninn runs it without a shell. `{source}` becomes `/src` in a container, or the host source path for a local command. |
| `network` | Default `false`. If `true`, the container gets network access. |
| `output` | `stdout-json`: stdout is one JSON value. It is the only value for now. |

- muninn looks for `~/.muninn/tools/<name>.yaml`, then for a bundled tool. If both exist, loading fails.
- The runner code adds the fixed Docker options: a read-only source mount at `/src`, `--network none` unless `network` is `true`, `--read-only` with a writable `--tmpfs /tmp`, `--cap-drop ALL`, `--security-opt no-new-privileges`, `--user` with the host UID and GID, `--pull never`, and `--rm`. A tool definition cannot change them.
- A nonzero exit code fails the node. The run record keeps the argv, the image, the image ID, the exit code, the duration, and stderr (0006).

Not covered here: the first milestone runs no tool nodes, so the runner waits until a flow needs one. Output files, conversion to a muninn result schema, a per-tool timeout, a run-time choice between Docker and local, and use as an agent tool can each come later as a new optional key.

## Why

- The design draft (5.2) sketched these keys. `run` is a list instead of a string, so no shell parses it and no argument needs quoting. OML 0013 rejects commas, quotes, and line breaks in mount paths for the same reason.
- One `{source}` placeholder replaces the draft's `mount` key. The same `run` list built both the Docker argv and the local argv (measured). OML 0013 also maps the source to `/src`.
- The Docker options come from OML 0013, where Joern and Noir ran with them. The run record keeps the image ID because a tag can move (OML 0013).
- Semgrep 1.185.0 and its digest are from Docker Hub on 2026-11-14 (measured). `p/default` downloads rules from the Semgrep Registry, so semgrep needs `network: true` (Semgrep docs, not run here).
