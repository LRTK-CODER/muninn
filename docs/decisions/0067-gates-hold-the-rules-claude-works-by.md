# 0067. Gates hold the rules Claude works by

- Status: accepted
- Date: 2026-11-27
- Issue: #314, #315, #316, #317
- Decided by: The user. On 2026-11-27 the user read a retrospective and said that rules have to be fixed with the harness. Claude answered with three gates, and the user said to go ahead. The commands, the file formats and what each check reads are Claude's, and the user has not read this text.

## Decision

Three actions of a development session go only through a command that checks the rule first: starting a real run, posting to GitHub, and merging. A Claude Code hook refuses the raw commands (`muninn run start`, `gh issue comment`, `gh pr merge` and their kin), and the commands of the top-level package `devgates` make the call after their checks pass. No environment variable turns the hook off.

A pass rule is a file with a machine-readable block. It is frozen on its issue before the first run, and code computes the verdict from the block: only `>` and `<` exist, so a value on the line is no verdict, and only runs started after the freeze count. The design is in `docs/superpowers/specs/2026-11-27-process-gates-design.md`.

## Why

- The pass rules were rewritten as text on 2026-11-27 (PR #311) and broken in the same session: a line of a rule was written after the first run had been read, numbers were written without reading the file, and a pull request that changed a bundled flow had been merged with no review. A review of the decision trail found them afterwards.
- A command that checks only when it is called leaves the choice with Claude. The hook takes the raw command away, as the hook for the benchmark answers already does.
- GitHub Actions cannot block a merge on a free private repository, and does not reach the start of a run or a post.
- The gates stop slips. A script that calls the raw command, or a record written by hand, still gets through, so the review of the decision trail stays.
