# Linux filesystem profile inspector

**Status:** experimental read-only POC. This profile is not connected to the evidence transaction, comparator, Runtime Preflight, or any apply path.

## Purpose

The identity comparator uses the exact pair `(st_dev, st_ino)`. Before treating that pair as useful cross-domain consistency evidence, the collector must identify the filesystem backing the host and container paths. This module parses caller-supplied Linux `/proc/self/mountinfo` text and classifies each path conservatively.

## Contract

- No subprocess, socket, filesystem read, or mutation occurs in this module.
- The caller supplies mountinfo text obtained independently in each namespace.
- The most-specific mountpoint covering the target path is selected.
- Escaped mountinfo path fields are decoded according to the proc mountinfo octal escape convention.
- Duplicate mount IDs, malformed records, invalid paths, and ambiguous resolution fail closed.
- Host and container profiles must both be `SUPPORTED`, with equal filesystem type and major:minor device, before a later identity comparison may consider proceeding.
- Mount IDs are retained for namespace-local diagnostics only and are never compared across namespaces.

## Initial classification

| Filesystem | Result | Reason |
|---|---|---|
| ext4 | `SUPPORTED` | Initial reviewed local-filesystem allowlist |
| XFS | `SUPPORTED` | Initial reviewed local-filesystem allowlist |
| OverlayFS | `INDETERMINATE` | `xino` and layer semantics are not established by mountinfo alone |
| NFS/NFS4, CIFS/SMB, FUSE, tmpfs, vfat, ZFS | `UNSUPPORTED` | Outside the reviewed local-filesystem profile |
| Unknown type | `INDETERMINATE` | No reviewed semantics |
| idmapped mount marker | `INDETERMINATE` | Requires separate ownership/mount semantics review |

This allowlist is deliberately narrow and provisional. `SUPPORTED` means only that the filesystem type is in the reviewed profile and both namespace observations identify the same major:minor device. It is not a guarantee of atomicity, stable inode lifetime, descriptor pinning, or authorization.

## OverlayFS

OverlayFS is not blanket-declared incompatible. It is classified `INDETERMINATE` because the mountinfo record alone does not establish the relevant `xino` configuration or the identity semantics of the particular path and layer. A later research stage may introduce a stronger, explicitly evidenced OverlayFS sub-profile; it must not infer one from the filesystem name.

## Remaining limitations

- The parser consumes supplied text; acquisition and provenance of each namespace's mountinfo remain the caller's responsibility.
- Mountinfo can change during collection. This module does not snapshot or pin a mount namespace.
- Equal major:minor values do not prove that the two paths are the same object; the comparator still has to compare aligned `(st_dev, st_ino)` pairs.
- This module does not detect every possible idmapped mount representation or filesystem-specific feature.
- No host/container transaction integration is included in this PR.

## Tests

Unit tests cover standard parsing, octal escapes, malformed and duplicate records, longest-prefix mount resolution, ext4/XFS allowlist behavior, OverlayFS indeterminacy, known unsupported and unknown filesystems, idmapped markers, and cross-domain profile compatibility.
