# 0053. Start the sub-agent when an attachment overshoots a file or names a folder

- Status: accepted
- Date: 2026-11-25
- Issue: #233
- Decided by: Claude. The user said on 2026-11-25 to fix #233 without asking. The user has not read this text.

## Decision

`spawn_subagent` no longer refuses a call for these two attachments.

- **A line range that ends past the last line** attaches the lines from its start to the last line. The marker names the range that was attached.
- **A folder** attaches the list of its entries, as `list_files` gives it. A line range given with a folder is ignored.

In both cases the reply of the tool starts with a line `muninn: ...` that tells the main agent what was attached. The text of an attached file or range is still the original, character for character.

A file with no lines that is attached with `start_line` 1 attaches like the whole empty file, with the note that it is empty.

A range that starts past the last line, a missing path, a path outside the three folders, a file that is not UTF-8 and a total above the limit are refused as before, and so is a folder with an entry whose name is not UTF-8. One refused attachment still refuses the whole call.

## Why

- In the two real runs of #207, muninn refused 17 of the 21 `spawn_subagent` calls. 10 named a folder and 6 gave a range that ends past the file. A refused call starts no sub-agent.
- The main agent repeated both mistakes across five rounds of one run, so the error text did not correct it.
- The lines that exist and the list of entries are what such a call asks for. A sub-agent can read the folder itself with its own tools.
