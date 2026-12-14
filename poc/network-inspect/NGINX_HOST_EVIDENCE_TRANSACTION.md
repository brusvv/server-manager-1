# Local host/container evidence transaction

**Status:** read-only experimental transaction coordinator. Not integrated into Runtime Preflight.

## Purpose

`nginx_linux_host_evidence_transaction.py` composes the local provenance stages and obtains two separate container observations and two separate host observations while one peer-verified Docker Engine session remains open.

## Transaction order

1. Validate the caller-provided host identity label.
2. Open one direct rootful Linux Docker Engine session and capture peer, Engine, container, and mount evidence.
3. Collect container sample A through the retained session. Each container collection performs its own two identical component walks.
4. Bind the exact expected host/runtime path pair to the Engine-reported bind mount.
5. Collect host sample A through the descriptor-relative no-follow host collector.
6. Collect container sample B through the same retained Engine session; require the Engine/container provenance to remain equal to the initial snapshot.
7. Collect host sample B through the no-follow host collector.
8. Run the repeated identity gate over all four host/container cross-pairs.
9. Close the same Engine session and revalidate peer process, socket path, and connection socket identity.
10. Only if every stage passes, create and structurally validate the request/envelope pair.

The order is retained in `host_samples` and `container_samples`. A concrete mismatch, incomplete sample, collector error, provenance drift, or close-time failure blocks the transaction. The gate compares aligned `(st_dev, st_ino)` pairs; it does not prove atomicity or prevent inode reuse.

## Filesystem-profile boundary

The filesystem-profile parser remains a pure parser of caller-supplied mountinfo text. This transaction does **not** yet acquire host and container mountinfo. The current Engine session exposes only constrained GNU-stat operations, not mountinfo acquisition. Consequently, a repeated identity match is consistency evidence only; it is not filesystem-profile approval and must not be used to authorize an apply. A follow-up stage must add a narrowly constrained, bounded, read-only mountinfo acquisition path for both namespaces and require compatible supported profiles before any future consumer can treat the identity result as eligible.

## Host identity scope

`expected_host_id` is a caller-provided label bound into the request and response. It is not cryptographic host attestation. This first local profile assumes the orchestrator and host collector execute on the same Linux machine that owns the explicitly configured local Unix socket. Remote agents, SSH/TCP Docker endpoints, proxies, rootless Engines, and Docker Desktop remain unsupported.

## Explicit non-claims

- Does not authenticate evidence against a malicious root user or compromised kernel.
- Does not pin file descriptors across all samples or eliminate replacement races between individual stat calls.
- Does not eliminate inode reuse.
- Does not establish compatible filesystem semantics; mountinfo acquisition remains a separate required stage.
- Does not integrate Runtime Preflight or change `SAFE_TO_CONSIDER`.
- No installer/Compose integration, writes, backups, reloads, rollback, or production actions.

## Tests

Tests inject the Engine session opener and host collector. They verify one retained Engine session, two separate container collection calls, two separate host observations, cross-sample drift blocking, mount-derived host paths, and fail-closed behavior for session, container, mount, host collection, and close-time provenance failures. No live Docker daemon or host filesystem is used.
