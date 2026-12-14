# Local host/container evidence transaction

**Status:** read-only experimental transaction coordinator. Not integrated into Runtime Preflight.

## Transaction order

1. Validate the caller-provided host identity label.
2. Open one direct rootful Linux Docker Engine session and capture peer, Engine, container, and bind-mount evidence.
3. Collect container identity sample A and bounded container mountinfo A through the retained Engine session.
4. Bind the exact expected host/runtime path pair to the Engine-reported bind mount.
5. Collect host identity sample A and bounded host mountinfo A.
6. Collect container identity sample B and bounded container mountinfo B through the same Engine session.
7. Collect host identity sample B and bounded host mountinfo B.
8. Require two stable, supported profiles on each side and all four compatible host/container profile cross-pairs.
9. Bind every component in both host walks and all four container walks to its kernel fdinfo `mnt_id`; the pure envelope validator resolves each component against the corresponding mountinfo snapshot and requires the IDs to match.
10. Only then run the four-pair repeated `(st_dev, st_ino)` identity gate.
11. Close the same Engine session and revalidate peer process, socket path, and connection socket identity.
12. Only if every stage passes, create and structurally validate the request/envelope pair.

Mount profile drift, unsupported/unknown filesystems, malformed or failed mountinfo acquisition, identity drift, collector errors, provenance drift, or close-time failures block envelope creation. OverlayFS remains `INDETERMINATE`.

## Filesystem profile rules

The profile inspector resolves the most-specific mount covering each exact path. Only ext4 and XFS are currently in the reviewed allowlist. Known network/special filesystems are `UNSUPPORTED`; unknown filesystems, idmapped mounts, and OverlayFS are `INDETERMINATE`. All four cross-pairs must agree on filesystem type and major:minor device. Within each namespace, the two target mount records must also retain mount ID, device, filesystem type, mountpoint, and path.

Mountinfo reads are bounded namespace-local snapshots, not pinned namespace handles. This is consistency evidence, not proof of atomicity, mount namespace immutability, or inode-lifetime uniqueness.

## Host identity scope

`expected_host_id` is a caller-provided label, not cryptographic host attestation. This local profile assumes the orchestrator and host collector execute on the same Linux machine that owns the explicitly configured local Unix socket. Remote agents, SSH/TCP Docker endpoints, proxies, rootless Engines, and Docker Desktop remain unsupported.

## Explicit non-claims

- Does not authenticate evidence against a malicious root user or compromised kernel.
- Does not pin file descriptors across all samples or eliminate replacement races between individual stat calls.
- Does not eliminate inode reuse or make observations atomic.
- Does not integrate Runtime Preflight or change `SAFE_TO_CONSIDER`.
- No installer/Compose integration, writes, backups, reloads, rollback, or production actions.

## Tests

Protocol v8 carries two host mount-ID arrays and four container mount-ID arrays; missing or mismatched component IDs block the envelope. This is the kernel's fdinfo mount identifier, not a direct `statx(2)` call, and it does not pin the mount or eliminate path replacement races.

## Tests

Tests inject the Engine session opener, host identity collector, and host mountinfo reader. They cover supported ext4/XFS, OverlayFS and known-unsupported blocking, target mount drift, cross-device mismatch, invalid acquisition, repeated identity drift, and close-time provenance failures. No live Docker daemon or host filesystem is used.