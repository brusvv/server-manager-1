# NGINX managed-path filesystem evidence inspector

**Status:** pure validation of caller-supplied `lstat` evidence. This module does not access the filesystem or execute commands.

## Contract

`inspect_path_evidence(path, observations, ...)` validates a complete root-to-leaf chain for one normalized absolute POSIX path. Every component must be present in exact order, including `/` and the target. Each observation contains:

- `path`: exact absolute path for this component;
- `kind`: `directory`, `regular`, or `other`;
- `mode`: permission/special bits only (0 through `0o7777`);
- `uid`, `gid`, `device`, `inode`: non-negative integers;
- `is_symlink`: boolean derived from `lstat`, not `stat`.

The inspector rejects incomplete/reordered evidence, symlinks at any component, non-directory parents, a non-regular target, malformed metadata, and (by default) group/world-writable components. Optional expected UID/GID constraints apply only to the leaf; no owner identity or numeric mode is assumed by default.

## Why this is a pure evidence contract

A future collector must use `lstat` semantics on each path component and preserve the exact observed chain. Using `stat` or resolving the path first would hide symlinks and invalidate the evidence. The collector must also ensure observations belong to the same host/container snapshot as the Docker mount and NGINX dump evidence.

## Limitations

- No actual `lstat` calls, filesystem reads, symlink resolution, or writes.
- Does not prove evidence freshness or prevent a path from changing after collection.
- Does not prove mount namespace identity or that host and container paths refer to the same inode.
- Does not decide a universal owner UID/GID or permission mode; callers must supply owner expectations when the deployment contract knows them.
- Does not check ACLs, capabilities, SELinux/AppArmor labels, immutable flags, hard-link count, or filesystem mount options.
- A passing result is not write authorization or apply authorization.
