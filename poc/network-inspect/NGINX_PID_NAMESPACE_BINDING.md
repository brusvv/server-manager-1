# PID namespace binding for host-side container inspection

**Status:** design contract for the read-only filesystem POC. No Engine API behavior, collector, evidence envelope, Runtime Preflight, or production behavior is changed by this note.

## Decision

`State.Pid` must not be passed directly to `open_process_root_handle()` until the collector proves that the PID number is interpreted in the same PID namespace by all relevant interfaces:

1. the Docker daemon that produced the inspect response;
2. the collector process calling `getpid()` and receiving `SO_PEERCRED`;
3. the PID namespace used by the procfs instance at the configured `proc_root`.

The supported first implementation should require these namespaces to be identical. PID translation across nested namespaces is deliberately not implemented. If any identity is unavailable or differs, the host-side container path collector must fail closed.

## Why the numeric PID is ambiguous

Linux PID namespaces have independent PID number spaces. A process has one PID in each ancestor namespace in which it is visible; system calls that accept a PID interpret it in the caller's PID namespace. The Linux `pid_namespaces(7)` documentation also specifies that a PID passed over a UNIX-domain socket is translated into the receiving process's PID namespace.

That makes `SO_PEERCRED`'s peer PID meaningful to the receiving process, not automatically to an arbitrary procfs mount. Separately, a procfs instance displays processes in the PID namespace selected when that procfs instance was mounted. `/proc/self` resolves to the caller's PID as represented by that procfs instance, which can differ from `getpid()` when the procfs mount belongs to another namespace.

Docker also supports containers configured with `--pid=host` or `--pid=container:<name|id>`. A container's PID namespace therefore cannot be inferred from its image, its container ID, or the fact that its Engine inspect request succeeded.

## Required proof before trusting `State.Pid`

### A. Prove the configured procfs view belongs to the collector

Use the exact configured `proc_root`; do not silently substitute `/proc` when another root was requested.

- Read the procfs `/self` magic link and require its numeric target to equal `os.getpid()`.
- Open `self/ns/pid` and `<os.getpid()>/ns/pid` relative to the configured procfs root and compare their namespace-object identities (`fstat` device/inode).
- Require both reads to succeed and remain stable across the check.
- If the PID differs, the namespace identities differ, procfs is hidden/restricted, or the result is malformed, reject the procfs root.

The two checks are intentionally paired. A matching numeric PID alone can be coincidental across namespaces. A matching namespace identity alone does not prove that the procfs numeric directory refers to the collector process. Within one PID namespace, a PID identifies one process; the paired checks bind the procfs view to the collector's own process identity.

### B. Prove the Engine daemon uses that same PID namespace

The existing peer verification already obtains the daemon PID from `SO_PEERCRED` and checks its executable, credentials, start time, and socket identity. Extend the peer snapshot with the daemon's active PID namespace identity, opened through the verified procfs entry.

- Require the daemon PID namespace identity to equal the collector's active PID namespace identity.
- Re-read and compare the daemon process snapshot during session close, as the existing session already does for the other peer identity fields.
- Do not infer namespace equality from matching PID numbers, `argv[0]`, cgroup paths, Docker context, or socket path.
- A daemon in a child/ancestor PID namespace, Docker-in-Docker arrangement, remote Engine, rootless Engine, or ambiguous procfs view is unsupported for this first implementation.

This equality requirement is intentionally conservative. The `SO_PEERCRED` PID is translated into the receiver's namespace, while Docker's inspect PID is produced by the daemon. Requiring the daemon and collector to share the same active PID namespace removes the need to guess how `State.Pid` is translated between them.

### C. Bind inspect state to the exact Engine session

Only after A and B pass may a future caller consume the inspect PID. It must:

- use the existing persistent, peer-verified Engine Unix-socket session;
- request inspect for the exact full 64-character container ID and require the response `Id` to match exactly;
- require `State.Running` to be exactly `true` and `State.Pid` to be a positive integer (booleans are invalid);
- retain the initial full container ID, PID, running state, and validated mount list;
- after collection, re-inspect the same full ID over the same session and require the ID, running state, PID, and mount list to be unchanged;
- require the pinned process-root handle's pidfd to remain live and its start time, mount namespace, and root identity to revalidate;
- compare the target process mount namespace with the mount namespace independently observed through Engine exec mountinfo snapshots.

Any failed request, malformed field, identity drift, PID drift, mount-list drift, process exit, or namespace mismatch invalidates the entire collection. No partial evidence may be promoted.

## `NSpid` is diagnostic, not a fallback

`/proc/<pid>/status` exposes `NSpid` and `NStgid` namespace hierarchies. These fields can help explain a mismatch and can support future explicitly designed namespace translation. They must not be used as an automatic fallback in this milestone:

- the target process's parsed list does not by itself authorize selecting one of its PIDs;
- the daemon's and collector's namespace ancestry must be established, not guessed from list length;
- a fallback from a failed direct PID binding would weaken the fail-closed boundary.

Until a separate mapping contract is reviewed and tested, namespace inequality means unsupported, not 'try the next NSpid value'.

## Consequences for the implementation sequence

1. Add a pure/testable procfs-view identity probe and Linux tests for matching and mismatching `/proc/self` mappings. The probe must require a single-value self `NSpid` record, compare the namespace-object identity through `self/ns/pid` and the numeric self PID path, and recheck self identity after sampling.
2. Extend the Engine peer process snapshot with PID namespace identity and require it to match the collector before the Engine session can be used for host-side PID resolution.
3. Extend the same-session inspect result with validated `State.Running` and `State.Pid`, plus a re-inspect method that compares ID, state, PID, and mounts.
4. Only then connect the inspect PID to `open_process_root_handle()` from PR #46.
5. Keep path traversal, unique mount-ID collection, envelope changes, and protocol versioning in later isolated steps.

## References

- Linux kernel procfs documentation: https://docs.kernel.org/filesystems/proc.html — procfs PID-specific entries, `/proc/self`, and procfs mount options including `pidns=`.
- Linux `pid_namespaces(7)`: https://man7.org/linux/man-pages/man7/pid_namespaces.7.html — PID translation, namespace hierarchy, and procfs mount-time PID namespace behavior.
- Docker CLI `docker run --pid`: https://docs.docker.com/reference/cli/docker/container/run/#pid — `host` and `container:<name|id>` PID namespace modes.
- Docker Engine API container inspect: https://docs.docker.com/reference/api/engine/version/v1.47/#tag/Container/operation/ContainerInspect — source of the inspect state fields; this note deliberately does not assume cross-namespace PID translation semantics beyond the daemon's namespace.

## Scope boundary

This is a design/contract note only. It does not modify the Engine session, process-root helper, host or container collectors, evidence envelope, protocol version, Runtime Preflight, `SAFE_TO_CONSIDER`, installer/Compose behavior, VPS state, or production services.