# Linux Docker Engine peer probe

**Status:** read-only, mocked-testable Linux provenance probe. Not integrated into the evidence envelope or Runtime Preflight.

## Purpose

`nginx_linux_engine_peer.py` opens one explicitly configured Unix-domain socket and reads Linux `SO_PEERCRED`. It then checks the peer process through `/proc` and accepts only a narrow rootful Docker daemon profile.

The probe does **not** send an HTTP request or issue any Engine API call. It closes the socket after the peer check. A later stage must use the same verified connection for Engine API requests and revalidate process identity after the request.

## Acceptance profile

- Collector effective UID is 0.
- Socket path is normalized, absolute, non-root, a real socket (not a symlink), owned by UID 0, and not world-writable.
- Linux `SO_PEERCRED` returns a valid PID/UID/GID tuple.
- The peer's `/proc` effective UID/GID exactly match peer credentials and UID is 0.
- The process start time is parsed from `/proc/<pid>/stat`; the full process snapshot is read twice and must remain identical.
- The executable path must be exactly one of:
  - `/usr/bin/dockerd`
  - `/usr/sbin/dockerd`
  - `/usr/local/bin/dockerd`
- `/proc/<pid>/comm` must be exactly `dockerd`, and the basename of command-line `argv[0]` must be `dockerd`.
- Socket device/inode/owner/mode are checked again after the peer inspection and must not change.

The executable allowlist is intentionally conservative and is not a Docker version pin. Other installation paths are blocked until explicitly reviewed and tested; no basename-only or substring fallback exists.

## Failure behavior

Missing `SO_PEERCRED`, non-root collector/peer, proxy/intermediary process, unexpected executable, malformed procfs data, PID/process drift, socket replacement, permission errors, and unsupported arrangements all return `valid=False` with diagnostics. There is no Docker CLI fallback.

## Security boundary

- Peer credentials identify the process at the other end of the local socket; they do not prove host/kernel integrity or protect against a malicious root user.
- Executable path, comm, argv[0], and cgroup are process identity evidence under the rootful-host trust assumption, not cryptographic attestation.
- Socket activation, rootless Docker, Docker Desktop, SSH/TCP endpoints, proxies, and remote Engines remain unsupported.
- The probe is not yet bound to an Engine API response, full container ID, mount record, nonce, or authenticated evidence envelope.
- It does not compare host/container device or inode values.
- It does not access file contents or mutate any state.
- It does not integrate with Runtime Preflight and cannot change `SAFE_TO_CONSIDER`.

## Tests

All socket and process observations are injectable. Tests use fake sockets, synthetic procfs snapshots, and temporary procfs-shaped files; they do not connect to a real Docker daemon or inspect a host daemon.
