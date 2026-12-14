# Pure host/container bind-mount identity comparator

**Status:** pure comparison primitive only. Not called by the local evidence transaction, Runtime Preflight, or any execution path.

## API

`compare_host_container_bind_mount_identity(binding_result, host_inspection, container_inspection)` accepts the exact successful Engine mount binding and two validated filesystem inspections.

It returns one of:

- `MATCHED`: every aligned `(st_dev, st_ino)` pair is equal;
- `MISMATCHED`: at least one aligned pair or object kind differs;
- `INDETERMINATE`: required evidence, mount root, path alignment, or validation is missing/invalid.

## Comparison scope

Only the bind mount root and descendants beneath it are aligned. Ancestors above the host source and container destination are deliberately excluded because they belong to unrelated directory hierarchies.

For example, the comparator aligns `/opt/nginx` with `/etc/nginx`, then their `stream.d` children, then the target file. It does not compare `/opt` with `/etc`.

The exact `(st_dev, st_ino)` pair is compared. It does not compare UID/GID, mode, size, timestamps, or mount IDs as object identity.

## Interpretation

- `MATCHED` means numeric identity observations are consistent under the preconditions documented in `NGINX_HOST_CONTAINER_IDENTITY_GATE.md`.
- It does **not** prove atomicity, durable object identity, filesystem-wide inode stability, cryptographic authenticity, or safety to apply a configuration.
- The caller must independently establish that the filesystem profile is suitable for this comparison. The current evidence schema does not record filesystem type/profile, so the comparator itself cannot establish that prerequisite.
- The current collectors are path-based and do not hold host/container target descriptors across the complete transaction. Inode reuse and replacement races remain possible.
- A future orchestrator must strengthen the sampling protocol (including repeated host and container observations around the cross-domain comparison) and retain the result as consistency evidence only.

This module is intentionally not wired into the transaction. No Runtime Preflight status changes, no `SAFE_TO_CONSIDER` upgrade, no writes, backup, reload, rollback, installer/Compose integration, or production actions.

## Tests

Tests use synthetic valid filesystem inspections and a constructed Engine mount binding. They verify relative-path alignment, exact pair comparison, mismatch and indeterminate states, and that UID/GID differences are not misused as object identity.
