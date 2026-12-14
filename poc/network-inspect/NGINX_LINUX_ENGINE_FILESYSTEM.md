# Container filesystem collection over the verified Engine session

**Status:** read-only experimental collector. Not integrated into the evidence envelope or Runtime Preflight.

## Purpose

`nginx_linux_engine_filesystem.py` collects a complete root-to-leaf metadata chain inside the target container using the persistent `VerifiedEngineSession`. It does not invoke Docker CLI.

## Collection sequence

1. Open one verified Engine session for the exact full container ID.
2. Run `stat --version` through the same session and require GNU coreutils.
3. Build the normalized root-to-leaf component chain for the requested non-root absolute path.
4. For every component, run a fixed read-only operation that opens the path, reads its kernel `mnt_id` from `/proc/self/fdinfo/3`, and obtains metadata through the same open descriptor.
5. Stop immediately after observing a symlink or a non-directory parent.
6. Validate the first complete chain with the existing pure `inspect_path_evidence` validator.
7. Repeat the full chain and require byte-for-byte-equivalent normalized metadata observations and identical per-component mount IDs.
8. Close the Engine session; any peer-process, socket-path, or connection-socket drift returned by `close()` blocks the whole result.

The returned result includes the Engine API identity/mount result from the same session, the validated `FilesystemInspection`, and two component-aligned mount-ID arrays.

## Failure behavior

Missing GNU coreutils stat, exec failure, nonzero exit, stderr on success, malformed output, symlink, non-directory parent, incomplete chain, policy failure, metadata or mount-ID drift, missing/malformed fdinfo mount IDs, session-open failure, or close-time provenance drift all produce `valid=False`.

## Security boundary

- All container stat operations are Engine API exec calls over one peer-verified Unix socket. No Docker CLI or context resolution is involved.
- The collector does not execute arbitrary commands; it uses only the session's constrained stat operations.
- It does not yet orchestrate host-side filesystem collection or construct/authenticate the complete evidence envelope.
- It does not compare host/container device or inode values, prove host identity, add nonce/replay protection, or establish remote host attestation.
- No Runtime Preflight integration, no `SAFE_TO_CONSIDER` change, no writes, backup, reload, rollback, installer/Compose integration, or production actions.

## Tests

Tests use an injected session with synthetic GNU-stat output. They cover complete two-pass traversal, per-component mount-ID capture and drift, symlink/non-directory early stop, metadata drift, command errors, ownership policy, and close-time provenance failures. No Docker daemon or host filesystem is accessed.
