# 0077. A verifier the API declined is not started again by a call with no fingerprints

- Status: accepted
- Date: 2026-12-01
- Issue: #362
- Decided by: Claude, in the delegated run of 2026-11-30 and 2026-12-01. The issue left open what the stop gate tells the main agent. The user has not read this text.

## Decision

`verify_candidates` and `verify_records` remember, for the run, each fingerprint whose verifier the API declined. A call with no fingerprints leaves those out and names them in its reply. When every target is left out, no verifier starts. A call that names fingerprints is as decision 0075 says: muninn does not refuse it.

muninn's stop gate does not count a fingerprint with no record as open work when its candidate verifier was declined, so no work round asks for it. An audit that ends with such a fingerprint still without a record is incomplete. When the main agent wrote `complete`, muninn sets the result of the node and the two values of `run-metadata.json` to `incomplete` with the reason `verifier_declined`. The reasons of the hunting time and of a declined hunter come first.

A declined record verifier changes no status: the record stays as it is.

## Why

- A call with no fingerprints selects every candidate with no record, so it gave a declined candidate a fresh verifier with the same task. Decision 0072 says that muninn does not send a declined conversation again.
- The stop gate sent the main agent back for every fingerprint with no record and named `verify_candidates`, so muninn itself asked for the resend.
- An audit with a candidate that no verifier judged has not finished its validation, as an audit with a unit that no hunter examined has not finished its hunt (decision 0075).

## What it costs

- A candidate whose verifier was declined stays without a record unless the main agent writes one itself or names the fingerprint in a new call.
- muninn knows the declines only for the run in which they happened. A rerun starts with none.
- An audit with no stop gate (`critic_rounds: 0`) still has its output check ask for a record of such a fingerprint when it says `complete`. The problem it names tells the main agent to end the audit as incomplete. The bundled flow runs the gate.
- The reply names at most five of the fingerprints it left out and shortens a long one, as the other lists of these tools do. The count is exact.
