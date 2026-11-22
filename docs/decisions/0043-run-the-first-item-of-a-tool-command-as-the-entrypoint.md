# 0043. Run the first item of a tool's command as the container's entrypoint

- Status: accepted
- Date: 2026-11-22
- Issue: #168
- Decided by: Claude. The user has not read this text.

## Decision

muninn passes the first item of `run` to `docker run` as `--entrypoint` and the other items as its arguments. The program a tool definition names is the program that runs, whatever `ENTRYPOINT` the image has. This adds one option to the fixed options of 0008 and 0042.

## Why

- Decision 0008 says muninn runs the `run` list without a shell, and the same list is meant to work as a local command, where the first item is the program.
- With the list placed after the image name, an image that has an `ENTRYPOINT` received the whole list as arguments. An image built from the Noir image with `ENTRYPOINT ["echo"]` printed `noir --version` instead of running it (measured). With `--entrypoint noir` it printed the version (measured).
- The Noir image has no entrypoint, so the bundled tool runs the same command as before.
