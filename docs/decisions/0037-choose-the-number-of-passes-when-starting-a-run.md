# 0037. Choose the number of passes when starting a run

- Status: accepted
- Date: 2026-11-20
- Issue: #145
- Decided by: The owner proposed the option on 2026-11-20. Claude chose the details (range, which nodes, how it meets the flow version). The owner did not review this text.

## Decision

`muninn run start`, `run rerun`, `bench scan` and `bench rerun` take `--repeat N` (1 to 5). It replaces `repeat` on every node of the loaded flow whose result schema can merge passes, and leaves other nodes alone. Without it the flow file's value is used.

## Why

- The flow with the replaced value is the flow of the run. It is stored and hashed, so under decision 0035 a run with `--repeat 3` is another flow version than the same flow without the option.
- The range is the one the flow file allows (`MAX_REPEAT`). A flow with no node that can merge passes, or a value outside the range, stops the command with an error before any run starts.
- The option is applied once in `load_flow`, so the four commands compare, hash and rerun the same flow.
