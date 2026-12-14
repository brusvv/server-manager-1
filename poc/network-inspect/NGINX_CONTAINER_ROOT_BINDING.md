# Pinned container root bound to Engine inspect

**Status:** host-side acquisition primitive. This step opens a pinned process-root handle from the validated inspect PID and binds its mount namespace to the one observed through Engine exec.

## Acquisition sequence

1. Require an open `VerifiedEngineSession` whose initial inspect identity is bound to the exact full container ID.
2. Use the already validated positive `State.Pid` with `open_process_root_handle()` and the exact `proc_root` validated when the Engine session was created.
3. Read the mount namespace identity through the session's fixed read-only Engine exec operation.
4. Require the process-root mount namespace device/inode pair to equal the Engine exec mount namespace pair.
5. Re-inspect the exact container on the same HTTP connection and require unchanged ID, `Running`, PID, and mounts.
6. Revalidate the pidfd-pinned process root before returning the handle.

`VerifiedContainerRoot.revalidate()` repeats process-root validation, Engine exec mount-namespace observation, and same-session container reinspection. Any failure closes the pinned process descriptors and returns invalid.

## Trust boundaries

- No PID translation or `NSpid` fallback.
- No Docker CLI, reconnect, arbitrary command, or caller-supplied Engine exec argv.
- No arbitrary symlink traversal is added; the existing process-root helper intentionally follows only `/proc/<pid>/root`.
- This proves the process root and Engine exec mount namespace agree at the sampled checks. It does not yet collect paths, traverse mount points, or produce filesystem evidence.

## Scope

No container path collector, statx unique mount-ID collection, evidence envelope/protocol change, Runtime Preflight integration, `SAFE_TO_CONSIDER` changes, VPS access, or production writes.