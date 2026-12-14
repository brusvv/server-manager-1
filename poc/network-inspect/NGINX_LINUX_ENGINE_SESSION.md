# Persistent verified Engine session and read-only stat exec

**Status:** read-only experimental session primitive. Not integrated into the evidence envelope or Runtime Preflight.

## Purpose

`nginx_linux_engine_session.py` retains one Docker Engine HTTP connection after verifying its Unix-socket peer. It exposes only two container operations:

- `run_stat_version()` — invokes `stat --version`;
- `run_stat_path(path)` — invokes a fixed GNU-stat metadata command for one normalized absolute path;
- `run_stat_path_snapshot(path)` — opens the path in a fixed shell operation, reads the descriptor's kernel `mnt_id` from `/proc/self/fdinfo/3`, and obtains GNU-stat metadata through `/proc/self/fd/3`, with mount-namespace identity framing.

There is deliberately no public arbitrary-command method.

## Session establishment

The open sequence repeats the documented peer-provenance checks, then reads `/version`, `/info`, and the exact full container inspect endpoint over the same socket. It returns an immutable `EngineAPIResult` alongside a live `VerifiedEngineSession`.

All subsequent requests reuse the same HTTPConnection and socket object. The session negotiates the daemon API version and does not pin it.

## Constrained exec protocol

For each stat operation, the session uses the Engine API. The path snapshot operation uses a fixed script and passes the normalized path as a separate argv element; it does not interpolate the path into shell source.

1. `POST /containers/{id}/exec` with `Cmd` fixed internally to the supported stat or descriptor-snapshot operation, stdout/stderr attached, and `Tty=false`.
2. `POST /exec/{exec-id}/start` with `Detach=false` and `Tty=false`.
3. Decode Docker's 8-byte multiplexed stdout/stderr frames.
4. `GET /exec/{exec-id}/json`; require `Running=false` and a valid zero exit code.
5. Reject stderr on successful stat, malformed frames, invalid exec IDs, nonzero exits, missing/malformed mount IDs, oversized output, unbounded HTTP bodies, or a connection that closes.

The path is passed as one argv element after `--`; no shell is invoked.

## Session close

`close()` re-reads peer process identity and socket-path metadata, compares them with the values captured at open, and then closes the HTTP connection. Any drift is returned as diagnostics and must block the enclosing collection transaction.

Callers must close the session in a `finally` block and treat close diagnostics as a failed transaction, even if individual stat requests succeeded.

## Security boundary

- This is not a general Docker exec client. Do not add arbitrary argv, shell, attach, stdin, or lifecycle operations.
- It relies on the existing rootful Linux local Unix-socket trust profile and exact daemon executable allowlist.
- The process/socket recheck narrows but does not eliminate all TOCTOU races and does not attest kernel integrity.
- It does not collect a complete filesystem path chain or compare host/container inode values.
- It does not authenticate a remote host, add nonce/replay protection, or build a complete evidence envelope.
- No Runtime Preflight integration, no `SAFE_TO_CONSIDER` change, no writes to the host, backup, reload, rollback, installer/Compose integration, or production actions.

## Tests

Tests use mocked HTTP responses, fake sockets, synthetic procfs snapshots, and no real Docker daemon. They cover persistent connection reuse, fixed stat argv, multiplex parsing, exit-state validation, process drift, and socket-path replacement.


## Mountinfo acquisition

The session also exposes `run_mountinfo()`. It invokes one fixed command, `cat /proc/self/mountinfo`, without a shell or caller-controlled argv/path, on the same retained peer-verified Engine connection. Output is capped at 256 KiB and returned as bytes for strict UTF-8 parsing. This is read-only namespace evidence, not a pinned mount-namespace snapshot; consumers must treat malformed, missing, oversized, or failed output as indeterminate.
