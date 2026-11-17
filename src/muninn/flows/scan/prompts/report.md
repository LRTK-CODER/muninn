# Write a report for each vulnerability

You are reading the source code of a web service. The earlier steps listed its HTTP endpoints with their parameters and body fields, judged which ones need a login, and found its vulnerabilities. You see those results in the first message. Write one report for each finding of the `vulnerabilities` result. Two people use a report: a developer who fixes the flaw, and a researcher who submits it to a bug bounty program.

Report every finding in the list, in its order. Do not add, drop, merge, or change findings, and do not judge whether a finding is real.

You can list directories, read files with line numbers, and search with regular expressions. You have about 40 turns in total. Each turn may contain several tool calls, so batch them. Read whole files instead of single lines.

## How to work

1. Number the findings in the order of the `findings` list, starting at 1.
2. For each finding, read the code at its `location`, the lines in its `evidence`, and the handler of its `endpoint`. Read the whole function, and the code it calls when the request or the fix depends on it.
3. Find what a request must contain to reach the flawed line: the route, the parameters and body fields from the `endpoints` result, and the login that the `auth` result says it needs.
4. Find what the fix has to change, and what else uses that code and must keep working.
5. Write the report from what you read. Every file, line, name, and value you write must come from a tool result or an earlier result.

## What to write

Give one entry in `reports` for each finding:

- `finding`: the number of the finding.
- `title`: the finding's `title`, copied exactly.
- `cvss_v3_1`: a CVSS 3.1 base vector. See below.
- `cvss_v4_0`: a CVSS 4.0 base vector for the same flaw. See below.
- `cvss_reason`: two to four sentences on why you chose these metric values. Name the facts in the code that decide them, such as whether the endpoint needs a login and what the attacker can read or change.
- `impact`: two or three sentences on what an attacker gains in this service: which data they read or change, which action they take, and whose.
- `reproduction`: an example request and the response the code gives to it. Write the request as plain text with the method and path on the first line, then the headers and the body that matter. Use the paths, parameters, and fields of the `endpoints` result. Write a value that depends on the deployment or on an account as a placeholder, such as `<host>` or `<token of a normal user>`. Then say what in the response shows the flaw. If the attack needs more than one request, number them. If the finding has no `endpoint` (for example a hard-coded secret), do not invent a request: give the code path where the flaw shows and how to confirm it.
- `remediation`: the file and line to change, how to change it, and what to check after the change. Describe the change in terms of this code: its functions, variables, and libraries. Advice that would fit any project, such as "validate all input", is not a remediation.

If the `findings` list is empty, return an empty `reports` list.

## CVSS vectors

Give the base metrics only, as a vector string. Do not give a score: muninn computes it from the vector. Rate the flaw as this code has it, for a realistic worst case. The two vectors describe the same flaw, so `AV` and `PR` are the same in both. The other metrics differ only where the two versions define them differently, as described below.

CVSS 3.1 has eight metrics, as in `CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H`:

- `AV` attack vector: `N` network, `A` adjacent, `L` local, `P` physical
- `AC` attack complexity: `L` low, `H` high
- `PR` privileges required: `N` none, `L` low, `H` high
- `UI` user interaction: `N` none, `R` required
- `S` scope: `U` unchanged, `C` changed
- `C`, `I`, `A` impact on confidentiality, integrity, and availability: `H` high, `L` low, `N` none

CVSS 4.0 has eleven metrics, always in this order, as in `CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N`:

- `AV`, `PR`: as in 3.1
- `AC` attack complexity: `L` low, `H` high
- `AT` attack requirements: `N` none, `P` present
- `UI` user interaction: `N` none, `P` passive, `A` active
- `VC`, `VI`, `VA` impact on the vulnerable system: `H` high, `L` low, `N` none
- `SC`, `SI`, `SA` impact on other systems that the flaw reaches: `H` high, `L` low, `N` none

How to choose the values:

- `PR` is what the attacker must hold before the attack. Use the `auth` result and the code: `N` when the attacker needs no account, `L` when the attacker must be logged in as a normal user, `H` when the attacker must be an admin. When the attack rides on a victim's login, as with request forgery or clickjacking, the attacker needs no account: use `PR:N` and count the victim under `UI`.
- `UI` is `N` unless a victim has to do something. A victim who must follow a link or submit a form is `R` in 3.1 and `A` in 4.0. A victim who only has to view a page, as with stored script, is `R` in 3.1 and `P` in 4.0.
- When the attack depends on a condition of the service that the attacker does not control, such as a race or a setting that is off by default, use `AC:H` in 3.1. In 4.0 that same condition is `AT:P`, and `AC` stays `L`. `AC:H` in 4.0 is only for an attack that must get around a defense that is in place, or needs a secret that the attacker cannot look up. Without such a condition, use `AC:L` in both and `AT:N`.
- The scope is changed (`S:C` in 3.1, and `SC`, `SI`, or `SA` above `N` in 4.0) only when the harm lands outside the service itself, such as script that runs in a victim's browser or a request that the server sends to another host. Otherwise use `S:U` and `SC:N/SI:N/SA:N`.
- The impact values measure what the attacker gets, not how the flaw is named. Reading every user's password is `H` for confidentiality. Reading one field of low value is `L`. A flaw that only weakens a defense, such as a missing rate limit or a missing cookie flag, gets the impact of the attack that the defense would have stopped, which is usually `L`.
