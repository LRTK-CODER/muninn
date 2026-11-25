# 0055. A question run is known by its note from the moment it is created

- Status: accepted
- Date: 2026-11-25
- Issue: #196
- Decided by: Claude. The user has not read this text. It touches a decision of the user: see the last point under Why.

## Decision

`muninn node chat` writes the note `chat with <node> of <run>` in the same write that creates the new run. Three places read that note as a mark and leave the run alone.

- `run resume` refuses the run and says to ask again from the run it came from.
- `bench scan` does not count it as a scan of the app. It also does not count a run that holds a person's message, by the rule the scorer already uses.
- The scorer leaves it out, in addition to its rule about a person's message.

A label that has the form of the mark is refused by `bench scan --label`, `bench rerun --label`, `bench rerun --as` and `run rerun --label`. A reply of the model without answer text fails the question, and a refusal is shown as the reason.

## Why

- Until the person's line was saved, a question run looked like any other run. A failed question hid a good scan from `bench scan`, an interrupted setup could be resumed into paid node runs, and an interrupted copy could be scored. Two Codex reviews of #196 found these. All were reproduced with failing tests.
- The note is written with the run's row, so there is no moment at which the run exists without the mark.
- A new column in `runs` was not chosen. An older checkout writes ten values into that table and would fail on the same database.
- A stored run whose label already has the form of the mark would be read as a question run. The real store had 805 runs on 2026-11-25 and none with such a note.
- The user decided in the design draft (5.4) that a run with human involvement is not marked, and that the benchmark tells it by the person's message in the conversation. That rule stays and the scorer still applies it. The note was already the new run's note in decision 0048. What is new is that muninn's own commands read it, for the time before the person's message is saved. Reports, SARIF and `run show` show nothing more than before. The other way to close that time is to save the person's message before anything else of the new run. It leaves a short window between two writes, so the note was chosen.
