# 0029. Write the controls table in named parts and merge them

- Status: accepted
- Date: 2026-11-18
- Issue: #105
- Decided by: Claude, inside the delegation of decision 0024 (how a feature is built). It changes how the table of decision 0028 is written. The stored result form that the user approved does not change.

## Decision

The `controls` node writes `endpoint-controls/1` in parts. muninn asks for 25 named endpoints per answer and merges the parts by method and path. The model writes each cell as one string, such as `missing auth.py:38`, and muninn turns it into the stored `verdict` and `evidence` form. A correction replaces only the entries it names. An entry with a cell that muninn cannot read is left out and asked for again.

This extends the review loop of 0016 for this result. The other results are written and reviewed as before.

## Why

- With object cells, the model gave 0 and 8 of 110 endpoints as the structured answer (#105).
- With string cells and one answer, two runs wrote all 110 endpoints and a third wrote 12. One garbled cell of 1,430 dropped a whole answer, and a correction that held 11 entries replaced a table of 110.
- With named parts of 25, the table held all 110 endpoints with no issue left, in 432 seconds.
