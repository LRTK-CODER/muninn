# 0013. Run only models that have a price

- Status: accepted
- Date: 2026-11-15
- Issue: #38
- Decided by: the user on 2026-11-15

## Decision

muninn refuses to run a node whose model has no entry in the loaded price data. `run start` and `run resume` exit with an error naming the node and the model, before any run is recorded or changed. With no price data at all, every model is unpriced, so every run is refused. This replaces the part of 0012 that let a run proceed with an unknown cost when a model or the whole price file was missing.

## Why

- A run's cost is then never unknown because of a missing price. It stays unknown only when a model reply carries no usage data.
