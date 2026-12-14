# Mount ID lifetime and unique mount identity

**Status:** design investigation after protocol v8. No collector or envelope behavior is changed by this note.

## Finding

The protocol-v8 collector reads `mnt_id` from `/proc/self/fdinfo/<fd>` for the exact descriptor used for path metadata. This is the ordinary mount ID used by `/proc/<pid>/mountinfo`; it is suitable for resolving a descriptor's mount against the corresponding namespace-local mountinfo snapshot.

That identifier is not a permanent identity. The kernel documentation for `mountinfo` explicitly says that the mount ID may be reused after `umount`. The `fdinfo` documentation defines `mnt_id` by reference to that same mount ID. Consequently, repeated equality of ordinary `mnt_id` values does not rule out an unmount/remount sequence that reuses the number between observations.

## `STATX_MNT_ID_UNIQUE`

`statx(2)` provides a stronger value through `STATX_MNT_ID_UNIQUE`, introduced in Linux 6.8. The returned `stx_mnt_id` is then a unique mount ID that is guaranteed not to be reused while the system is running. It is the identifier used by `listmount(2)` and `statmount(2)`.

The unique value is **not** the first-field mount ID in `/proc/self/mountinfo`. Therefore, it cannot replace the protocol-v8 `fdinfo` value in the existing validator: the validator still needs the ordinary namespace-local ID to resolve each path component against the exact mountinfo snapshot.

`statx(2)` supports querying an already-open descriptor by passing an empty path and `AT_EMPTY_PATH`; the documentation explicitly permits descriptors opened with `O_PATH`. A future collector can therefore request `STATX_MNT_ID_UNIQUE` against the same descriptor used for `fstat`/metadata, without reopening the path.

The returned `stx_mask` must be checked for `STATX_MNT_ID_UNIQUE`. Merely passing the bit in the request mask is insufficient: the kernel reports which fields were actually supplied, and unsupported fields have their mask bit cleared. A missing bit, syscall error, malformed value, or unavailable syscall interface must fail closed if unique identity is a required gate.

## Recommended evidence contract

Do not replace the current ordinary mount ID. If the stronger gate is implemented, carry two distinct values for each opened path-component descriptor:

1. `mount_id`: the ordinary `fdinfo mnt_id`, validated against the matching mountinfo record exactly as in protocol v8.
2. `mount_id_unique`: the `STATX_MNT_ID_UNIQUE` result from `statx` on that same open descriptor, used only for non-reuse identity comparisons.

Require the unique ID to remain stable across repeated observations of the same component within the host collector, and independently within the container collector. Do not require host and container unique IDs to be equal: a bind mount visible inside the container is a distinct mount instance from its host-side source mount.

Both values must be captured while the descriptor remains open. The unique ID must not be reconstructed from path strings, `st_dev`, inode numbers, or the mountinfo table.

## Runtime and compatibility constraints

- `STATX_MNT_ID_UNIQUE` requires Linux 6.8 or newer. Older kernels may ignore an unknown request bit and return a successful `statx` call without the requested field; the `stx_mask` check must detect this.
- The collector needs a direct `statx(2)` interface. A shell `stat` utility or the existing `fdinfo` parser does not expose the unique value.
- Host and container collectors need the same semantics. The container operation must obtain the unique ID from the same descriptor that supplies the metadata, inside the retained Engine session.
- Do not assume Python, a `statx` command, a particular libc wrapper, compiler, or architecture-specific syscall number is present in the container. Select and test a deliberate implementation strategy before changing the collector.
- If the runtime cannot provide the unique field, preserve the current protocol-v8 behavior only as the explicitly weaker ordinary-mount-ID gate, or fail closed when the stronger gate is configured as mandatory. Do not silently label ordinary IDs as unique.

## Scope of the stronger guarantee

A non-reused unique mount ID improves mount-instance continuity checks. It does not pin the mount, hold the descriptor open beyond collection, make the multi-step transaction atomic, authenticate the evidence sender, prevent path replacement before the descriptor is opened, or authorize configuration changes. Existing namespace, mountinfo, path, inode, peer, and transaction gates remain necessary.

## Decision for the next implementation step

**Do not bump the envelope protocol or change the collector yet.** First choose and prove a direct `statx` implementation that works on both the host and supported container environments. Then add focused tests for successful unique-ID retrieval, missing `stx_mask` support, older-kernel behavior, malformed output, repeated unique-ID drift, and binding both IDs to the same descriptor. Only after that should a new envelope protocol carry the unique-ID samples.

## References

- Linux man-pages, [`statx(2)`](https://man7.org/linux/man-pages/man2/statx.2.html): `STATX_MNT_ID_UNIQUE` (Linux 6.8), `AT_EMPTY_PATH`, descriptor-based queries, `stx_mask`, and the non-reuse guarantee.
- Linux kernel documentation, [The `/proc` filesystem](https://docs.kernel.org/filesystems/proc.html): `mountinfo` mount IDs may be reused after unmount; `fdinfo` `mnt_id` refers to the mount containing the open file.
- Linux man-pages, [`proc_pid_fdinfo(5)`](https://man7.org/linux/man-pages/man5/proc_pid_fdinfo.5.html): meaning and availability of `mnt_id`.
