# Repeated host/container filesystem profile gate

**Status:** read-only experimental gate. Not integrated into Runtime Preflight.

## Contract

The gate accepts exactly two resolved mount profiles from the host namespace and two from the container namespace. Every profile must be `SUPPORTED` and resolve the exact Engine-derived path supplied for its namespace.

Within each namespace, the two observations must preserve the target mount identity: mount ID, major:minor device, filesystem type, resolved mountpoint, and inspected path. Then all four host/container cross-pairs must pass `compare_filesystem_profiles()`: filesystem type and major:minor device must match.

A known unsupported filesystem returns `UNSUPPORTED`; unresolved/unknown or OverlayFS returns `INDETERMINATE`; target mount drift returns `MISMATCHED`. Only `SUPPORTED` permits the identity gate to run.

## Transaction integration

The live transaction now gathers host and container mountinfo twice, interleaved with the two identity observations, while retaining one peer-verified Engine session. Container mountinfo comes from fixed bounded `run_mountinfo()`; host mountinfo comes from the fixed-path no-follow bounded reader. Both are parsed by the existing pure profile inspector. Failure to acquire, decode, resolve, or compare any sample blocks envelope creation.

The gate deliberately leaves OverlayFS `INDETERMINATE`. It does not infer `xino` behavior from a filesystem name or partial mount options.

## Limitations

Mountinfo reads are namespace-local snapshots, not pinned namespace handles. Repeated samples reduce undetected drift but do not make collection atomic, prevent mount-ID reuse, pin mount topology, or prove that the process cannot change namespaces between reads.

No Runtime Preflight integration, no `SAFE_TO_CONSIDER` change, no installer/Compose integration, no writes, and no production actions.