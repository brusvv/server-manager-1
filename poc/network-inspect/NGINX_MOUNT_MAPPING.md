# Explicit NGINX host/runtime mount mapping

**Status:** pure validation of caller-supplied Docker inspect mount data. No Docker command, filesystem access, symlink resolution, or deployment discovery is performed.

## Contract

`resolve_bind_mount_mapping(host_path, runtime_path, mounts)` requires the caller to supply:

- the exact host-side managed include path;
- the exact path expected inside the NGINX container;
- the mount list in Docker inspect shape (`Type`, `Source`, `Destination`, `RW`).

A mapping is accepted only when exactly one `Type=bind` mount maps the host path to the runtime path by the same relative suffix beneath `Source` and `Destination`. For example, a host file under `/srv/server-manager` maps to the corresponding file under `/etc/nginx/server-manager` only if those exact source and destination roots are present in the supplied mount data.

The function rejects relative, non-normalized, root, or dot-segment paths; malformed mount records; non-boolean `RW`; missing mappings; and multiple matching bind mounts.

## What this does not prove

- The mount list came from the intended, currently running NGINX container.
- The container identity is stable or the data is fresh.
- The host file or any parent directory is not a symlink.
- The host file exists, is regular, has safe ownership/permissions, or is writable.
- No other Docker mount overlays or shadows the destination.
- The NGINX process actually loaded the path. That is a separate `nginx -T` dump-inspection check.
- The mount is appropriate for future writes. `RW` is reported, not used as authorization.

This function is a narrow path-relation validator, not a deployment adapter and not an apply gate. The POC still has no real Docker inspect adapter, no TargetRegistry integration for this artifact kind, and no filesystem mutation.
