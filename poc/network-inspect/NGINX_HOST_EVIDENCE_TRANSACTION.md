# Local host/container evidence transaction

**Status:** read-only experimental transaction coordinator. Not integrated into Runtime Preflight.

## Purpose

`nginx_linux_host_evidence_transaction.py` is the first in-process composition of the existing provenance stages. It keeps one peer-verified Docker Engine session open while collecting container metadata, resolving the Engine-reported bind mount, and collecting the derived host path.

## Transaction order

1. Validate the caller-provided host identity label.
2. Open one direct rootful Linux Docker Engine session and capture peer, Engine, container, and mount evidence.
3. Collect the complete container runtime path through that still-open session; require GNU stat, a complete no-symlink chain, and two identical walks.
4. Bind the exact expected host/runtime path pair to exactly one Engine-reported bind mount using the existing pure mapping validator.
5. Collect the derived host path with the existing descriptor-relative no-follow host collector.
6. Close the same Engine session and revalidate peer process, socket path, and connection socket identity.
7. Only if every stage passed, create a request/envelope pair with a fresh UUID, 256-bit random nonce, and monotonic collection interval.
8. Validate the envelope with the existing pure schema validator.

The host collector is called only with the host path derived from the verified Engine inspect result. It is not called if container collection or mount binding fails.

## Host identity scope

`expected_host_id` is a caller-provided label that is bound into the request and response. It is not cryptographic host attestation. This first profile assumes the orchestrator and host collector execute on the same Linux machine that owns the explicitly configured local Unix socket. Remote agents, SSH/TCP Docker endpoints, proxies, rootless Engines, and Docker Desktop remain unsupported.

## Evidence boundary

A valid result means the in-process stages completed and the structural envelope validator accepted the bound records. It does not authenticate evidence against a malicious root user or compromised kernel. It does not compare host/container device or inode fields yet; that remains a separate future stage after provenance and filesystem semantics receive review.

No Runtime Preflight integration, no `SAFE_TO_CONSIDER` change, no installer/Compose integration, no writes, backup, reload, rollback, or production actions.

## Tests

Tests inject the Engine session opener and host collector. They verify the single-session lifetime, mount-derived host path, sequencing, and fail-closed behavior for session, container, mount, host collection, and close-time provenance failures. No live Docker daemon or host filesystem is used.
