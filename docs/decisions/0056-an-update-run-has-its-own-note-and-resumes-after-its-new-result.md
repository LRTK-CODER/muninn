# 0056. An update run has its own note and resumes only after its new result exists

- Status: accepted
- Date: 2026-11-25
- Issue: #197
- Decided by: Claude. The user has not read this text.

## Decision

`muninn node chat --update` writes the note `update by chat with <node> of <run>` when it creates the run. `bench scan` and the scorer leave such a run out, as they do a question run (0055), and a label of that form is refused. `run resume` refuses the run until its chat node has the new result. After that it resumes at the first later node that is not finished.

## Why

- 0055 makes `run resume` refuse every run with the chat mark, because a question run has nothing to resume. An update run has: the nodes after the chat node run again and can stop on a limit.
- Before the new result exists, a resume would start the chat node from its prompt or run later nodes with the old result. The design of 0048 allows neither.
- The two kinds of run must be told apart from the first write, for the reason given in 0055. So each has its own note.
