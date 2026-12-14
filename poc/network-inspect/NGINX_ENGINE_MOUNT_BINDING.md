# Engine-reported bind mount to host/runtime path binding

**Status:** pure read-only composition stage. Not integrated into host filesystem collection, evidence-envelope assembly, or Runtime Preflight.

## Purpose

`nginx_linux_engine_mount_binding.py` accepts a successful `EngineAPIResult` and resolves one exact expected host path to one exact runtime path using the Engine-reported container mount records.

It delegates path relationship, uniqueness, overlap, and shadowing checks to the existing `resolve_bind_mount_mapping` validator rather than duplicating that logic.

## Required bindings

- Engine API result must be marked valid.
- Returned container ID must exactly match the expected full lowercase 64-character ID.
- Engine ID must be nonempty.
- Engine peer identity must be present, rootful, and use the supported executable allowlist.
- The expected host and runtime paths must map through exactly one Engine-reported bind mount.
- Missing, malformed, ambiguous, or shadowed mount relationships are rejected.

The returned `EngineMountBinding` preserves Engine ID, container ID, peer identity, and the exact `BindMountMapping` record.

## Security boundary

This module is pure composition, not a collector or authenticator. A caller can construct an `EngineAPIResult` object; this module does not independently prove that it came from the live-socket adapter. The trust comes from keeping the adapter result in the same trusted in-process transaction and must be preserved by any future orchestrator.

It does not inspect the host or container filesystem, prove the path exists, resolve symlinks, compare device/inode values, authenticate a host, add nonce/replay protection, or establish that a mount is writable/safe to mutate.

No Runtime Preflight integration, no `SAFE_TO_CONSIDER` change, no writes, backup, reload, rollback, installer/Compose integration, or production actions.

## Tests

Tests construct immutable Engine API result fixtures and exercise exact mapping, container/Engine binding, missing/duplicate mounts, shadowing, and invalid path inputs. No Docker daemon, socket, filesystem, or network access is performed.
