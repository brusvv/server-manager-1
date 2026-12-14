# Direct Docker Engine API adapter

**Status:** read-only experimental adapter. It is not integrated into Runtime Preflight or the host evidence envelope.

## Purpose

`nginx_linux_engine_api.py` opens one explicitly configured Linux Unix-domain socket, verifies its peer with `SO_PEERCRED` and procfs, and then performs Docker Engine HTTP API requests over that **same socket object**.

The adapter never invokes Docker CLI, reads Docker contexts, uses SSH/TCP, or reconnects after peer verification.

## Transaction

1. Require a normalized absolute socket path, full lowercase 64-character container ID, and collector effective UID 0.
2. Require the socket path to be a real root-owned Unix socket and not world-writable.
3. Connect once and obtain `SO_PEERCRED`.
4. Read the peer process twice and require matching PID, effective UID/GID, start-time identity, exact supported executable path, `comm=dockerd`, and `argv[0]` basename `dockerd`.
5. Install the already-connected socket object into one `http.client.HTTPConnection`; do not call its connect method.
6. Request `/version`, negotiate the daemon's reported API version without pinning it, then request `/v{ApiVersion}/info` and `/v{ApiVersion}/containers/{full-id}/json`.
7. Require HTTP 200, persistent keep-alive responses, bounded response bodies, valid JSON, a nonempty Engine ID, exact returned container ID, and structurally valid Mounts.
8. Re-read peer process identity and socket path metadata. Reject process drift, socket replacement, or a connection object that no longer references the verified socket.
9. Close the connection and return immutable structured evidence.

## Returned data

- Engine peer identity (PID, start-time ticks, effective UID/GID, executable path).
- Engine ID from `/info`.
- Engine API version and daemon version from `/version`.
- Exact full container ID from inspect.
- Mount records with type, source, destination, and RW flag.

Mount records are observations only. This adapter does not decide which mount is authoritative for a target path; the separate pure mount-mapping validator must do that next.

## Failure behavior

Non-root collector, missing `SO_PEERCRED`, unsupported peer, malformed API responses, HTTP errors, connection close, oversized response, malformed mount data, wrong container ID, process drift, and socket-path replacement all produce `valid=False`. There is no Docker CLI or reconnect fallback.

## Security boundary and limitations

- The peer probe still relies on the narrow rootful Linux Docker profile and exact executable allowlist documented in `NGINX_LINUX_ENGINE_PEER_PROBE.md`.
- This does not prove kernel/host integrity or protect against a malicious root user.
- The socket path is checked before and after the API transaction, but this is not a complete descriptor-relative filesystem provenance proof.
- HTTP responses are bounded to 1 MiB each; the adapter does not implement arbitrary Docker API streaming endpoints.
- Only the minimum read-only endpoints are used: `/version`, `/info`, and container inspect.
- No host/container inode comparison, nonce authentication, evidence-envelope integration, Runtime Preflight gate, or `SAFE_TO_CONSIDER` change.
- No writes, container lifecycle actions, backups, reloads, rollback, installer/Compose integration, or production actions.

## Tests

Tests use an injected socket and HTTP connection, synthetic procfs snapshots, and mocked socket metadata. They do not connect to a real Docker daemon or execute Docker CLI.
