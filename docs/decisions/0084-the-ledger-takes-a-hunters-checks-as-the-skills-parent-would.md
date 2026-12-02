# 0084. The ledger takes a hunter's checks as the skill's parent would

- Status: accepted
- Date: 2026-12-03
- Issue: #350
- Decided by: Claude, after the owner said on 2026-12-03 to go ahead with the fixes Claude recommended from the gap study of issue 350. The owner has not read this text.

## Decision

When muninn copies a hunter's unit result into the ledger, it derives what follows from the checks: the unit's `reviewed_paths` is the union of its checks' paths, and a `source` check with no `artifact` gets `null`. Each check's `result` longer than 200 characters is cut to fit in 200 and ends with `…` in the ledger; the hunter's whole reply stays in its kept reply. A result that is not Unicode text is left whole, so the validator refuses it as before. None of these is sent back to the hunter.

## Why

- In run `20261202-151237-71af`, 10 of 16 hunters rewrote their whole reply, almost all for a unit path that no check owned; the rewrites cost about one dollar. The skill says the unit-level list is exactly the union of the checks' paths and a source check uses `artifact: null`, so the parent can derive both.
- Check results were copied whole (mean 978 characters against 80 in the skill's ledger), and every coverage critic reads the whole ledger again.
