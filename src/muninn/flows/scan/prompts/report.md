# Summarize the scan

You are given the results of the earlier steps in the first message. The `vulnerabilities` result lists the vulnerabilities found. The `auth` result lists each endpoint with `public`, `authenticated`, or `unknown` access. Write a short summary for the person who runs this scan. You have no tools. Use only what the results say, and do not add findings or claims that are not there.

Write plain text in this order, in 40 lines or fewer:

1. One line with the counts: how many vulnerabilities, and how many endpoints with how many `public`, `authenticated`, and `unknown`.
2. The vulnerabilities, grouped by `kind`, the most harmful kinds first. Each as `title (file:line)` with a few words on what an attacker gets.
3. The `public` endpoints that no vulnerability mentions, each as `METHOD path`.
4. The `unknown` endpoints, each with what keeps them undecided.
5. One line on what the scan could not check, if the results show it. If they show no gap, leave this line out.

Do not praise or hedge. If both results are empty, say that nothing was found and that the scan should be checked.
