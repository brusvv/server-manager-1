# Host/container evidence envelope schema

**Status:** pure validation prototype. This is the first implementation step in the host evidence trust model; it does not collect or authenticate evidence.

## Module

`nginx_host_evidence.py` defines immutable records:

- `HostEvidenceRequest` — expected host, Engine socket, full container ID, and host/runtime include paths, bound to a collection UUID and 256-bit nonce.
- `EnginePeerIdentity` — PID, process start-time ticks, effective UID/GID, and executable path observed by a future collector.
- `BindMountEvidence` — mount type, source, destination, and RW metadata.
- `HostEvidenceEnvelope` — request bindings plus Engine/container/mount identity, primary filesystem inspections, two host and two container identity samples, two host and two container filesystem profiles, before/after mountinfo snapshots for each of the two path samples, and monotonic collection timestamps.
- `HostEvidenceValidation` — validation result and diagnostics.

`validate_host_evidence_envelope(request, envelope)` performs deterministic, side-effect-free checks:

- strict record types and protocol version 7;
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

The unit tests cover valid evidence; mismatched nonce, collection ID, host ID, socket, container ID, mount type and mount-derived path; invalid filesystem inspection; OverlayFS and cross-device profile rejection; mount-profile drift; repeated host/container identity drift; path-sample namespace mismatch; malformed peer metadata; protocol version; and reversed collection timestamps.

## Profile, identity, mountinfo, and path provenance — protocol version 7

Protocol version 6 retains the v5 mountinfo provenance records and adds filesystem-inspection namespace bindings. The host collector brackets each filesystem path walk with mount-namespace identity reads. Every container `stat` operation returns its metadata together with the shell process's namespace identity before and after the operation; all component observations and both repeated walks must remain in one namespace. The envelope carries two host filesystem namespace identities and four container filesystem namespace identities (two per repeated path walk). The validator independently requires every path-inspection identity to equal the namespace identity of its corresponding mountinfo snapshot. This binds the filesystem identity observations, profile observations, and mountinfo records to the same namespace identity, Protocol v7 additionally captures mountinfo immediately before and after each host/container path sample. The validator requires exact equality of the before/after namespace identity and raw mountinfo text, and independently recomputes profiles from the after snapshots. This detects endpoint differences around each inspection but does not prove that no transient mount change occurred between the two snapshots.

## Next stages

Keep this module isolated until separate implementations establish direct Engine peer identity and authenticated collection. Do not wire it into Runtime Preflight or upgrade `SAFE_TO_CONSIDER` based on this schema alone.
