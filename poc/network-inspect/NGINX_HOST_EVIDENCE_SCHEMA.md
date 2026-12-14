# Host/container evidence envelope schema

**Status:** pure validation prototype. This is the first implementation step in the host evidence trust model; it does not collect or authenticate evidence.

## Module

`nginx_host_evidence.py` defines immutable records:

- `HostEvidenceRequest` — expected host, Engine socket, full container ID, and host/runtime include paths, bound to a collection UUID and 256-bit nonce.
- `EnginePeerIdentity` — PID, process start-time ticks, effective UID/GID, and executable path observed by a future collector.
- `BindMountEvidence` — mount type, source, destination, and RW metadata.
- `HostEvidenceEnvelope` — request bindings plus Engine/container/mount identity, primary filesystem inspections, two host and two container identity samples, two host and two container filesystem profiles, and monotonic collection timestamps.
- `HostEvidenceValidation` — validation result and diagnostics.

`validate_host_evidence_envelope(request, envelope)` performs deterministic, side-effect-free checks:

- strict record types and protocol version 4;
- two stable mount-namespace identity samples per side; host and container identities need not differ;
- canonical collection UUID and 64-character lowercase hexadecimal nonce;
- exact request/response binding for host, socket, container, and both paths;
- full lowercase 64-character container ID;
- normalized absolute paths;
- Engine peer metadata shape;
- bind-mount type and host path derivation from mount source/destination;
- valid host and container filesystem inspections for their exact expected paths;
- two host and two container filesystem profiles, all `SUPPORTED`, stable within each namespace, and compatible across all four cross-pairs;
- primary inspection fields equal sample zero, and all four host/container identity cross-pairs match on aligned `(st_dev, st_ino)` values;
- positive monotonic timestamps in nondecreasing order.

## Important non-guarantees

A valid result means only that the supplied records are structurally valid and internally bound to the supplied request.

It does **not**:

- prove that the claimed host identity is genuine;
- prove that the socket peer is Docker Engine;
- prove Docker Engine locality;
- verify PID/start-time/executable observations against `/proc`;
- prove freshness or prevent replay;
- authenticate the envelope or its sender;
- authorize writes, backups, reloads, rollback, or configuration application.

The nonce is a request/response binding field here, not an authentication mechanism. The pure validator intentionally has no clock, OS, socket, process, Docker, or filesystem access.

## Tests

The unit tests cover valid evidence; mismatched nonce, collection ID, host ID, socket, container ID, mount type and mount-derived path; invalid filesystem inspection; OverlayFS and cross-device profile rejection; mount-profile drift; repeated host/container identity drift; malformed peer metadata; protocol version; and reversed collection timestamps.

## Profile, identity, and mountinfo provenance — protocol version 5

Protocol version 4 carries two resolved filesystem profiles for the host and two for the container, two independent host and two independent container filesystem identity observations, and two mount-namespace object identity observations per side (`st_dev`, `st_ino`), each embedded with the exact bounded `mountinfo` text acquired in the same snapshot operation. The validator independently reruns both pure gates against the envelope's exact host/runtime paths: the repeated profile gate and the four-pair repeated identity gate. The primary inspection fields must equal sample zero; the validator does not trust a caller-provided gate status. Any unsupported, indeterminate, incompatible, or drifting profile set invalidates the envelope. Any mismatching or indeterminate repeated identity comparison also invalidates it. Protocol v5 embeds the bounded raw mountinfo text alongside the namespace identity for each snapshot; the pure validator recomputes the resolved profile from that exact text.

## Next stages

Keep this module isolated until separate implementations establish direct Engine peer identity and authenticated collection. Do not wire it into Runtime Preflight or upgrade `SAFE_TO_CONSIDER` based on this schema alone.
