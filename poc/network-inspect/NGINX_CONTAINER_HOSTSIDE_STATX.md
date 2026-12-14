# Host-side STATX_MNT_ID_UNIQUE for container paths

**Status:** research/design note for the read-only filesystem POC. No collector implementation, protocol change, Runtime Preflight integration, or production action is included.

## Decision

`/proc/<pid>/root` is a viable candidate for collecting container path descriptors from the host, without requiring Python, GNU coreutils, a shell, or a compiler inside the container. This is supported by the documented procfs semantics: the link exposes the target process's filesystem view, including its mount namespace and per-process mounts.

This is **not yet an approved implementation contract**. It is valid only for a local rootful Linux Docker Engine whose `State.Pid` can be resolved in the collector's `/proc` PID namespace. Remote Engines, rootless Engines, Docker Desktop, daemon/container PID-namespace mismatches, and inaccessible procfs entries must remain unsupported and fail closed.

## Why the approach can work

1. Docker container inspect can provide the init process PID (`State.Pid`) for a running container.
2. The current Engine session already binds inspect and later read-only operations to one rootful daemon peer and one persistent Unix-socket connection. The current `EngineAPIResult` retains the full container ID and mount records, but does **not** retain `State.Pid`; that is a required future extension.
3. Opening `/proc/<pid>/root` gives the collector a directory FD rooted in the target process's filesystem view. The procfs documentation explicitly says this view includes the target's namespaces and set of mounts.
4. Descriptor-relative traversal from that root FD can open each path component without running code in the container. The existing host collector's `O_PATH`/`O_NOFOLLOW` and `fstat` approach is a useful basis, but must be adapted to accept an already-open root FD rather than opening the collector's `/`.
5. `statx(2)` with `AT_EMPTY_PATH` and `STATX_MNT_ID_UNIQUE` can then be called on each already-open component FD. The unique mount ID is guaranteed not to be reused while the system is running. The ordinary `fdinfo mnt_id` remains necessary for binding each observation to the matching mountinfo record; the unique ID supplements it and does not replace it.

## Required identity and race controls

Do not trust a bare PID returned by inspect. A future implementation must:

- Require inspect to report the exact requested full container ID, `State.Running == true`, and a positive integer `State.Pid`.
- Capture the PID from the same verified Engine session that supplied the mount list; do not query a different socket, CLI context, or daemon.
- Open a pidfd for that PID and retain it throughout collection. If pidfd support is unavailable, do not silently downgrade to an unpinned numeric PID.
- Open and retain a `/proc/<pid>` directory FD; read the process start-time identity and mount namespace identity through that pinned proc entry.
- Open the `root` magic link relative to the pinned proc directory FD with `O_PATH | O_DIRECTORY | O_CLOEXEC`. This is the one intentional magic-link traversal. Do not follow arbitrary magic links in the target filesystem.
- Compare the target process mount-namespace identity (`/proc/<pid>/ns/mnt`) with the namespace identity independently observed by the existing Engine exec mountinfo snapshots. A mismatch means the PID's root view is not proven to be the same namespace as the current Engine exec view; fail closed.
- Re-inspect the exact container through the same Engine session after collection and require the container ID, running state, and `State.Pid` to remain unchanged. Also require the pidfd to remain live and the pinned process start-time and namespace identities to remain stable.
- Keep the root FD and every component FD open while reading both ordinary and unique mount IDs and metadata from the same descriptor. Do not resolve a path again between `fstat` and `statx`.
- Reject symlinks and non-directory parents exactly as the existing collector does. Never permit `..`, empty components, control characters, or caller-controlled path interpolation.
- Treat permission failures, procfs hidepid restrictions, PID-namespace mismatch, unsupported statx mask, missing pidfd, process exit, PID drift, namespace drift, or incomplete component coverage as invalid evidence.

## Path resolution

The procfs `root` entry is a magic link. It must be followed deliberately at the single boundary where the target root FD is acquired. After that, traverse relative to the root FD using descriptor-relative opens with `O_NOFOLLOW` and `O_PATH` (or a carefully reviewed `openat2` contract). Do not apply `RESOLVE_NO_MAGICLINKS` to the initial `/proc/<pid>/root` open because that would reject the very procfs magic link being intentionally used. If `openat2` is used for subsequent traversal, explicitly use `RESOLVE_NO_MAGICLINKS` and a beneath/in-root constraint; otherwise retain the existing component-by-component no-follow traversal and reject every symlink.

## Evidence model changes required later

The current protocol v8 carries ordinary mount IDs for the host and container observations. A future container-side unique-ID implementation must add component-aligned unique-ID arrays to the container collector result and envelope, and independently validate:

- exact component count and positive integer IDs;
- two repeated walks per sample and two outer samples;
- stable unique IDs for each corresponding component within the target process's mount namespace;
- the ordinary mount ID from the same descriptor still resolves to the corresponding record in the exact before/after mountinfo snapshot;
- the process PID, process start time, and mount namespace remain bound to the same Engine container identity for the entire transaction.

Do **not** require host unique mount IDs to equal container unique mount IDs. They identify distinct mount instances and serve as per-side lifetime/stability evidence. The existing `(st_dev, st_ino)` cross-side comparator remains a separate gate.

## Important limitations

- `STATX_MNT_ID_UNIQUE` prevents mount-ID reuse while the system is running; it does not pin the mount, freeze the mount namespace, make the transaction atomic, or prevent path replacement before a descriptor is opened.
- A pidfd pins process identity/lifetime, not the process's root directory or mount namespace against all changes. The retained root FD pins the root object after it is opened; namespace and inspect rechecks are still required.
- `/proc/<pid>/root` permissions are governed by ptrace-style access checks. A hardened host may deny access even to a root-running collector; denial must remain a fail-closed result.
- The Docker Engine `State.Pid` is useful only when its PID numbering is meaningful in the collector's procfs namespace. The implementation must prove this through the namespace checks rather than assuming it.
- This technique does not authenticate a compromised dockerd, malicious root, or compromised kernel.
- No claim of atomicity, race freedom, host attestation, configuration authorization, or production readiness is made.

## Suggested implementation sequence

1. Extend the Engine inspect result with validated `State.Running` and `State.Pid`, plus a same-session re-inspection method.
2. Add a small host-side process-root handle that owns pidfd, proc directory FD, root FD, start-time identity, and mount namespace identity; make close/recheck errors fatal.
3. Refactor the host collector to accept an already-open root FD and preserve its current no-follow descriptor traversal.
4. Add direct unique-ID extraction for each descriptor and retain ordinary `mnt_id` from that same descriptor.
5. Add container unique-ID arrays to the evidence envelope and independent pure validation; bump protocol version only when the complete contract is implemented.
6. Add synthetic unit tests plus an opt-in Linux integration test using a disposable mount namespace and process. The integration test must demonstrate that opening `/proc/<pid>/root` from the host returns the target mount's unique ID, including a nested bind mount, and that PID exit/replacement and namespace mismatch fail closed.

## References

- [`proc_pid_root(5)`](https://man7.org/linux/man-pages/man5/proc_pid_root.5.html) — target process root and filesystem view, including namespaces and per-process mounts.
- [`statx(2)`](https://man7.org/linux/man-pages/man2/statx.2.html) — `STATX_MNT_ID_UNIQUE`, `AT_EMPTY_PATH`, and unique mount-ID lifetime.
- [`pidfd_open(2)`](https://man7.org/linux/man-pages/man2/pidfd_open.2.html) — stable process reference and process-exit observation.
- [`openat2(2)`](https://man7.org/linux/man-pages/man2/openat2.2.html) — `RESOLVE_IN_ROOT` and `RESOLVE_NO_MAGICLINKS` path-resolution controls.

## Current implementation boundary

PR #44 remains host-side only. This note does not modify the container Engine exec collector, the envelope schema, Runtime Preflight, `SAFE_TO_CONSIDER`, installer/Compose behavior, host files, backups, services, or production state.