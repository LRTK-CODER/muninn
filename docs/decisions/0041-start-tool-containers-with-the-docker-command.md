# 0041. Start tool containers with the docker command, on whichever engine it reaches

- Status: accepted
- Date: 2026-11-20
- Issue: #164
- Decided by: Claude. The user asked on 2026-11-20 for a review of a container engine written in Rust. The user has not read this text.

## Decision

muninn starts a tool container by running the `docker` command as a child process. muninn does not choose a container engine and has no setting for one. The engine is the one the user's Docker context points at. muninn is built and tested on Docker. Kiri, the Rust engine reviewed in #164, is neither required nor recommended for now.

## Why

- Decision 0008 writes the fixed options as `docker run` options, and OML ran Noir the same way (OML 0013).
- Kiri serves the Docker Engine API through a Docker context, so a user can switch to it with no change in muninn. The same holds for any engine that serves that API.
- Kiri's repository was created on 2026-11-02. Its 0.2.2 release of 2026-11-19 fixed isolation problems: the VM had been given the whole disk of the Mac, and seccomp profiles had not been applied. Tool nodes rely on that isolation. Kiri's documentation and code were read. Kiri was not run.
- youki is an OCI runtime that an engine calls. It is not an engine, and it runs on Linux only.
