# Host/container filesystem identity comparison gate

**Status:** research-backed decision contract. No identity comparison is implemented by this document. The current transaction still does not compare host/container `device` or `inode` values.

## Decision

A future comparison may use the pair **(`st_dev`, `st_ino`)** as a narrow consistency check for the exact object reached through one Engine-verified bind mount. It must not compare inode numbers alone, compare mount IDs across namespaces, or compare unrelated ancestors from the two absolute path chains.

A matching pair is evidence that both path views resolve to the same filesystem object under the supported assumptions. It is not cryptographic attestation, a durable object handle, or authorization to mutate configuration.

## Why the pair matters

Linux documents `st_dev` as the device on which the inode resides and `st_ino` as the inode number within that filesystem. Inode numbers are only guaranteed unique within a filesystem, so an inode number alone is insufficient. The comparison key must be the exact pair:

```text
(st_dev, st_ino)
```

Sources:

- Linux man-pages, `inode(7)`: https://man7.org/linux/man-pages/man7/inode.7.html
- Linux man-pages, `stat(3type)`: https://man7.org/linux/man-pages/man3/stat.3type.html

## Bind-mount and namespace assumptions

Docker documents that bind mounts expose a host path inside a container, and that bind mounts are created on the Docker daemon host rather than the Docker CLI client. Docker Desktop is different: its daemon runs inside a Linux VM. Therefore, a host/container comparison is only in scope for the existing first support profile: rootful Linux Docker Engine on a direct local Unix socket, with the host collector running on that same Linux host.

Sources:

- Docker Engine bind mounts: https://docs.docker.com/engine/storage/bind-mounts/
- Linux mount namespaces: https://man7.org/linux/man-pages/man7/mount_namespaces.7.html

Mount namespaces provide different mount-list views. The bind-mounted filesystem object can be visible through different paths in the two namespaces, but the mount IDs describe mount instances, not the underlying inode identity. Do not require host and container `statx.stx_mnt_id` values to match. The mount ID may be retained as namespace-local diagnostic evidence only.

## OverlayFS and filesystem caveats

OverlayFS does not provide a universal simple `st_dev`/`st_ino` model for every object. The kernel documentation notes that directories report the overlay device while non-directory objects may report a lower- or upper-layer device. Inode values may not be persistent or uniform in all configurations; the `xino` feature changes some of these guarantees, but cannot be assumed from Docker mount metadata alone.

This does **not** prove that the pair will differ for the same object seen through a bind mount. It means the POC must not infer universal identity semantics from an unqualified pair comparison across every filesystem and overlay configuration.

Sources:

- Linux kernel OverlayFS documentation: https://docs.kernel.org/filesystems/overlayfs.html
- OverlayFS inode-property table: https://docs.kernel.org/filesystems/overlayfs.html#inode-properties

## Fields that must not be used as object identity

- `st_ino` alone: not globally unique.
- `st_dev` alone: identifies a filesystem device, not one object.
- `stx_mnt_id`: identifies the mount instance in a mount namespace; host and container mount IDs are not expected to match.
- `st_uid` / `st_gid`: ownership presentation can be affected by user namespaces and idmapped mounts; these fields remain policy evidence, not object identity.
- Mode, size, timestamps, link count, or pathname equality: useful diagnostics/policy signals, not a substitute for the device/inode pair.

The kernel's OverlayFS documentation describes idmapped mounts as changing how ownership and permissions are presented without changing how OverlayFS accesses its underlying layers.

## Exact comparison scope

The absolute path chains are not compared index-for-index. Their ancestors above the bind mount are unrelated:

- host: `/ → /opt → /opt/nginx → /opt/nginx/stream.d → file`
- container: `/ → /etc → /etc/nginx → /etc/nginx/stream.d → file`

For a mount mapping:

- source: `/opt/nginx`
- destination: `/etc/nginx`
- relative target: `stream.d/managed.conf`

the aligned comparison chain is:

- `/opt/nginx` ↔ `/etc/nginx`
- `/opt/nginx/stream.d` ↔ `/etc/nginx/stream.d`
- `/opt/nginx/stream.d/managed.conf` ↔ `/etc/nginx/stream.d/managed.conf`

Every compared component must be derived from the exact successful `EngineMountBinding` result. Never accept caller-supplied independent host/container paths as proof of the relationship.

## Required gate semantics

A future pure comparator should return one of three explicit states:

| State | Meaning | Preflight consequence |
|---|---|---|
| `MATCHED` | Every required aligned component has an equal `(st_dev, st_ino)` pair and all prerequisites are present | Consistency evidence only; not apply authorization |
| `MISMATCHED` | At least one aligned pair differs | `BLOCKED` |
| `INDETERMINATE` | Missing/invalid evidence, unsupported filesystem semantics, path mismatch, non-bind mount, incomplete chain, or unsupported trust profile | `BLOCKED` |

No fallback may treat an unavailable device/inode value as a match.

## Sampling and TOCTOU boundary

The current transaction collects the container chain twice, then the host chain once, while retaining the verified Engine session. This improves consistency but does not make the observations atomic:

- each container stat operation is a separate Engine exec;
- the host collector performs descriptor-relative no-follow traversal, but it does not retain a target descriptor through the entire transaction;
- an object can be replaced between host and container observations;
- inode numbers can eventually be reused;
- matching observations do not prevent a later replacement after collection.

Therefore, a future comparator must be paired with a stronger sampling protocol before its result can influence any execution decision. At minimum, the design must add host-side repeated observations and a second container-side pass after host collection, compare the complete aligned pair sequence, and block on any drift. This narrows but does not eliminate TOCTOU. A stronger descriptor/handle-based protocol would need a separate design and adversarial tests.

## Implementation boundary

The next code stage may add only a pure comparator over already validated `FilesystemInspection` records and an `EngineMountBinding`. It must not:

- upgrade Runtime Preflight or change `SAFE_TO_CONSIDER`;
- authorize writes, backup, reload, or rollback;
- compare full path chains from `/`;
- compare mount IDs across namespaces;
- use UID/GID equality as a substitute for object identity;
- assume OverlayFS or another filesystem has universal inode stability;
- claim atomicity or cryptographic proof.

Until the sampling protocol is strengthened and the filesystem profile is explicit, a `MATCHED` result remains diagnostic consistency evidence only.
