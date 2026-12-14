# NGINX managed-path filesystem evidence collector

**Status:** read-only Linux/POSIX collector; not integrated into Runtime Preflight.

## Collection method

`collect_path_evidence(path, ...)` walks a normalized absolute path from `/` to the target using descriptor-relative operations:

- Opens `/` and each parent component with `O_RDONLY | O_DIRECTORY | O_NOFOLLOW`.
- Obtains directory metadata from the opened descriptor using `fstat`.
- Opens the leaf with `O_PATH | O_NOFOLLOW`, then obtains metadata with `fstat` on that exact descriptor.
- Reads the kernel-provided `mnt_id` from `/proc/self/fdinfo/<fd>` for every opened component; missing, malformed, or non-positive IDs fail closed.
- Returns one mount ID per path component, aligned with the filesystem inspection.
- Closes all opened descriptors in reverse order.
- Passes the complete observation chain to `inspect_path_evidence`.

A symlink parent cannot be traversed because opening that component with `O_NOFOLLOW` fails. A symlink leaf is observed without following it and rejected by the pure inspector. Unsupported platforms, missing `O_PATH`, or unavailable fdinfo mount IDs fail closed.

## Scope and limitations

- Linux/POSIX host path collection only. This does not inspect a Docker container filesystem.
- No file contents are read; no create, write, chmod, chown, rename, delete, backup, reload, or rollback operations occur.
- No Runtime Preflight integration yet.
- This narrows path-component symlink races by using already-open directory descriptors. It does not create an atomic snapshot of all metadata or prevent later changes after collection.
- It does not prove that the collected path is the same inode visible inside a container. Docker mount mapping and host/runtime inode correlation remain separate evidence requirements.
- It does not inspect ACLs, SELinux/AppArmor labels, capabilities, mount flags, immutable attributes, or hard-link policy.
- Group/world-writable components are rejected by default. Deployments that intentionally use such directories must make an explicit policy decision rather than silently bypassing the check.
