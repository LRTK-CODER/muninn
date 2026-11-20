# 0042. First version of tool nodes: images only, output passed on unchanged, Noir first

- Status: accepted
- Date: 2026-11-20
- Issue: #82
- Decided by: the user on 2026-11-20 chose tool nodes in Docker as the next feature and Noir as the first tool. Claude chose the rest. The user has not read this text.

## Decision

A flow node of kind `tool` runs one tool definition (0008) in a container and passes the tool's JSON to later nodes as `tool-output/1` (0006), unchanged. The first version adds three things to 0008:

- A definition must have an `image` with a digest. Local commands are not run yet.
- The runner adds `--env HOME=/tmp`, a container name and a `muninn.run` label to the fixed options. It limits a tool to 600 seconds and stops the container with `docker kill` on a timeout or an interrupt.
- muninn checks Docker and pulls a missing image before any node of a run starts. `docker run` keeps `--pull never`.

muninn ships a `noir` definition pinned to `ghcr.io/owasp-noir/noir:1.5.0@sha256:f78e6cea67cf71f08ddb13d6faf08e15c86e132eed671b9a7981328ae99fca54` and a flow `detect-noir` for measurement. The five bundled flows of today do not change. The design is in `docs/superpowers/specs/2026-11-20-tool-nodes-design.md`.

## Why

- Without an image a tool runs with no isolation and at whatever version the machine has. Benchmark runs need the same version each time (design draft 5.2).
- Noir 1.5.0 ran to the end on VAmPI with the fixed options of 0008: exit code 0, 0.26 seconds, 14 endpoints as one JSON object on stdout (measured, one run). Without `HOME` it warned that it could not create its settings folder. With `HOME=/tmp` it did not (measured).
- `docker run --rm` leaves the container running when the `docker` command is killed (OML 0013), so the runner stops it by name.
- A run that fails on a missing image after model calls wastes those calls, so the check comes first.
- Whether Noir's list improves the scores is not measured (#169). A default flow changes only after it meets a rule written before the run.
