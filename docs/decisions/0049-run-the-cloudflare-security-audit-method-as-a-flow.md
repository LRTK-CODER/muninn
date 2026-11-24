# 0049. Run the Cloudflare security-audit method as a flow, with code as the parent

- Status: superseded by 0051
- Date: 2026-11-24
- Issue: #199
- Decided by: the user decided on 2026-11-24 to apply the method of `cloudflare/security-audit-skill` to muninn as it is. Claude decided how, under the automatic progress rule. The user has not read this text.

## Decision

A new bundled flow, `audit`, runs the six phases of the skill. The skill's files are bundled unchanged at commit `c1c8a8c`, with its MIT license, and every method text a model receives is a verbatim part of them. muninn's code does what the skill tells the parent agent to do by rule: it builds the coverage ids, keeps the ledger's state table, assembles each prompt in the skill's fixed order, and applies the stop rule of the hunting waves. The ledger and the findings keep the skill's JSON shapes and are checked by the skill's own two validators, run unchanged with Node.js.

The five default flows do not change. No target code runs, so by the skill's own rule every lead stays `needs_validation`.

The design, with the list of places where muninn differs from the skill, is `docs/superpowers/specs/2026-11-24-audit-flow-design.md`.

## Why

- Most of what the skill asks of the parent is a rule, and code keeps a rule more exactly than a model. In the run of 2026-11-24 the parent agent listed five departures from the skill in its own report, and one attempt stopped after reconnaissance.
- Bundling the files unchanged and testing their hashes is the only way to show that the method text is the skill's.
- As nodes, the phases get muninn's run record, rerun, resume and spending cap. A wrapped coding-agent CLI would hide them and tie muninn to that CLI's models.
- Whether `audit` becomes a default flow, and how it is scored, are the user's decisions.
