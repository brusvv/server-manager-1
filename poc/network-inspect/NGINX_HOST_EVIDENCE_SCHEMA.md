# Host/container evidence envelope schema

**Status:** pure validation prototype. This is the first implementation step in the host evidence trust model; it does not collect or authenticate evidence.

## Module

`nginx_host_evidence.py` defines immutable records:

- `HostEvidenceRequest` — expected host, Engine socket, full container ID, and host/runtime include paths, bound to a collection UUID and 256-bit nonce.
- `EnginePeerIdentity` — PID, process start-time ticks, effective UID/GID, and executable path observed by a future collector.
- `BindMountEvidence` — mount type, source, destination, and RW metadata.
- `HostEvidenceEnvelope` — request bindings plus Engine/container/mount identity, both filesystem inspections, and monotonic collection timestamps.
- `HostEvidenceValidation` — validation result and diagnostics.

`validate_host_evidence_envelope(request, envelope)` performs deterministic, side-effect-free checks:

- strict record types and protocol version;
- canonical collection UUID and 64-character lowercase hexadecimal nonce;
- exact request/response binding for host, socket, container, and both paths;
- full lowercase 64-character container ID;
- normalized absolute paths;
- Engine peer metadata shape;
- bind-mount type and host path derivation from mount source/destination;
- valid host and container filesystem inspections for their exact expected paths;
- positive monotonic timestamps in nondecreasing order.

## Important non-guarantees

A valid result means only that the supplied records are structurally valid and internally bound to the supplied request.

It does **not**:

- authenticate the envelope or its sender;
- prove that the claimed host identity is genuine;
- prove that the socket peer is Docker Engine;
- prove Docker Engine locality;
- verify PID/start-time/executable observations against `/proc`;
- prove freshness or prevent replay;
- compare host/container device or inode values;
- authorize writes, backups, reloads, rollback, or configuration application.

The nonce is a request/response binding field here, not an authentication mechanism. The pure validator intentionally has no clock, OS, socket, process, Docker, or filesystem access.

## Tests

The unit tests cover valid evidence and mismatched nonce, collection ID, host ID, socket, container ID, mount type, mount-derived path, filesystem path/validity, malformed peer metadata, protocol version, and reversed collection timestamps.

## Next stages

Keep this module isolated until separate implementations establish direct Engine peer identity and authenticated collection. Do not wire it into Runtime Preflight or upgrade `SAFE_TO_CONSIDER` based on this schema alone.
