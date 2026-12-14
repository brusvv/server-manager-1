# Host/container evidence envelope schema

**Status:** pure validation prototype. This is the first implementation step in the host evidence trust model; it does not collect or authenticate evidence.

## Module

`nginx_host_evidence.py` defines immutable records:

- `HostEvidenceRequest` — expected host, Engine socket, full container ID, and host/runtime include paths, bound to a collection UUID and 256-bit nonce.
- `EnginePeerIdentity` — PID, process start-time ticks, effective UID/GID, and executable path observed by a future collector.
- `BindMountEvidence` — mount type, source, destination, and RW metadata.
- `HostEvidenceEnvelope` — request bindings plus Engine/container/mount identity, primary filesystem inspections, two host and two container identity samples, two host and two container filesystem profiles, before/after mountinfo snapshots for each of the two path samples, per-component kernel mount IDs for both host walks and all four container walks, and monotonic collection timestamps.
- `HostEvidenceValidation` — validation result and diagnostics.

`validate_host_evidence_envelope(request, envelope)` performs deterministic, side-effect-free checks:

- strict record types and protocol version 8;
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

## Profile, identity, mountinfo, and path provenance — protocol version 8

Protocol v6 added namespace-bound mountinfo snapshots and repeated path-walk namespace identities. Protocol v7 brackets each host/container path sample with before/after mountinfo snapshots and requires exact equality of namespace identity and raw mountinfo text. Protocol v8 adds per-component kernel mount IDs for both host walks and all four container walks. The validator resolves every component against the corresponding mountinfo snapshot and requires the descriptor's mount ID to equal the selected mountinfo record. These endpoint checks do not prove that no transient mount change occurred between snapshots, do not pin mounts, and do not eliminate all path-resolution races.

## Per-component mount ID binding — protocol version 8

For each host path component, the collector opens the object through descriptor-relative traversal and reads the kernel-provided `mnt_id` field from `/proc/self/fdinfo/<fd>` for that exact descriptor. The container collector uses a fixed read-only shell operation: it opens the requested component, obtains metadata through `/proc/self/fd/3`, and reads the same descriptor's `mnt_id` from `/proc/self/fdinfo/3`. The value is carried separately from `(st_dev, st_ino)`.

The envelope carries two host mount-ID arrays and four container mount-ID arrays (two walks per outer sample). The pure validator parses the associated after-snapshot `mountinfo`, resolves the most-specific mount record covering every inspected component, and requires the recorded kernel mount ID to equal that record's `mount_id`. Missing, malformed, non-positive, or mismatched IDs reject the envelope.

This implementation reads the kernel's fdinfo mount identifier rather than invoking the `statx(2)` syscall directly; it avoids requiring a `statx` userspace utility or a particular libc wrapper. It is not evidence authentication and does not pin mounts or eliminate races between the descriptor observation and surrounding snapshots.

## Next stages

Keep this module isolated until separate implementations establish direct Engine peer identity and authenticated collection. Do not wire it into Runtime Preflight or upgrade `SAFE_TO_CONSIDER` based on this schema alone.
