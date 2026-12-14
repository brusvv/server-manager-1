# Descriptor-relative traversal from a verified container root

**Status:** read-only Linux POC stage stacked on the verified root binding from PR #51. This module is not integrated into Runtime Preflight.

## Contract

\`collect_container_path_from_root()\` accepts a normalized relative POSIX path and a root object that owns the pidfd-backed \`root_fd\` from \`VerifiedContainerRoot\`.

The collector:

1. Revalidates the process-root/Engine identity before traversal.
2. Opens each component relative to the preceding directory FD with Linux \`openat2(2)\`.
3. Sets \`RESOLVE_BENEATH\`, \`RESOLVE_NO_SYMLINKS\`, and \`RESOLVE_NO_MAGICLINKS\` for every component lookup. It does not silently fall back to \`openat(2)\` or numeric absolute paths.
4. Uses \`O_PATH | O_NOFOLLOW | O_CLOEXEC\` for each opened component and \`O_DIRECTORY\` for parents. A final symlink may be returned as an \`O_PATH\` FD by Linux; \`fstat()\` identifies and rejects it without following it.
5. Collects component metadata with \`fstat()\` on the exact descriptor used for traversal.
6. Collects the ordinary \`mnt_id\` through the exact configured procfs \`fdinfo\` view and \`STATX_MNT_ID_UNIQUE\` through \`statx(2)\` against that same descriptor.
7. Revalidates the process root, repeats the entire path walk, and requires identical component metadata and both mount-ID sequences. It also resamples the retained first-walk descriptors before acceptance.
8. Revalidates the process root after collection and closes every child descriptor. A cleanup failure invalidates the result.

The returned component arrays are aligned root-to-leaf. The root FD supplied by PR #51 is index zero; the relative path components follow it.

## Mount crossings

The collector deliberately does **not** set \`RESOLVE_NO_XDEV\`. Docker bind mounts and other mount points can be legitimate parts of a container's filesystem layout, including managed NGINX paths.

Instead, every component receives both an ordinary and a unique mount ID. A change in either ID pair is returned as a \`mount_boundaries\` entry. This is evidence, not approval: a future caller must bind the ordinary IDs to mountinfo obtained through the same verified Engine session and apply an explicit mount-boundary policy before using the path as an authorized managed target.

\`STATX_MNT_ID_UNIQUE\` is required. If the running kernel/filesystem cannot provide it, collection fails closed; ordinary mount IDs alone are not substituted.

## Rejection conditions

- Absolute, empty, non-normalized, \`.\` or \`..\` path components, control characters, NUL, or backslash.
- A symlink or procfs magic-link component.
- An attempt to resolve outside the pinned root.
- A non-directory parent or non-regular final target.
- Unsupported \`openat2\` ABI/kernel or unavailable \`STATX_MNT_ID_UNIQUE\`.
- Missing/malformed ordinary mount-ID evidence.
- Process-root, container identity, path metadata, or mount-ID drift during repeated sampling.
- Any descriptor cleanup failure.

## Scope and limitations

- Read-only metadata only. No file contents are opened or read.
- No Docker CLI, \`docker exec\`, shell, reconnect, arbitrary command execution, writes, chmod/chown, rename, delete, backup, reload, or rollback.
- The collector does not decide whether a mount boundary is acceptable. It reports boundaries for a later same-session Engine mountinfo binding gate.
- Two descriptor-relative walks and retained FDs narrow replacement races but do not create an atomic filesystem snapshot. Filesystem state may change after the final sample.
- No integration with the evidence envelope/protocol, Runtime Preflight, installer/Compose, or \`SAFE_TO_CONSIDER\`.
- No VPS or production actions.
