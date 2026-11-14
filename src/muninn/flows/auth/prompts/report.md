# Summarize the scan

You are given the results of the earlier steps in the first message. The `auth` result lists each endpoint with `public`, `authenticated`, or `unknown` access. Write a short summary for the person who runs this scan. You have no tools. Use only what the results say, and do not add endpoints or claims that are not there.

Write plain text in this order, in 25 lines or fewer:

1. One line with the counts: how many endpoints, and how many are `public`, `authenticated`, and `unknown`.
2. The `public` endpoints, each as `METHOD path (file:line)` with a few words on why it is open. These come first because they are the findings.
3. The `unknown` endpoints, each with what keeps them undecided.
4. One line on what the scan could not check, if the results show it, such as access enforced outside the source. If the results show no gap, leave this line out.

Do not list the `authenticated` endpoints one by one. Do not praise or hedge. If the `auth` result is empty, say that no endpoints were found and that the scan should be checked.
