#!/usr/bin/env python3
"""Bind a peer-verified Engine inspect result to one exact host/runtime path pair.

This is a pure composition layer. It does not collect evidence, inspect the
filesystem, or authenticate a caller-created EngineAPIResult object.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from nginx_linux_engine_api import EngineAPIResult
from nginx_linux_engine_peer import SUPPORTED_DOCKER_EXECUTABLES
from nginx_mount_mapping import BindMountMapping, resolve_bind_mount_mapping
from nginx_host_evidence import EnginePeerIdentity

_CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class EngineMountBinding:
    engine_id: str
    container_id: str
    engine_peer: EnginePeerIdentity
    mapping: BindMountMapping


@dataclass(frozen=True)
class EngineMountBindingResult:
    valid: bool
    binding: EngineMountBinding | None
    diagnostics: tuple[str, ...]


def bind_engine_mount_to_expected_paths(
    engine_result: object,
    *,
    expected_container_id: object,
    expected_host_path: object,
    expected_runtime_path: object,
) -> EngineMountBindingResult:
    """Resolve exactly one Engine-reported bind mount for the requested paths.

    The Engine result must be successful and internally bound to the exact
    requested full container ID. The existing pure mapping validator then
    rejects missing, ambiguous, malformed, or shadowed mount relationships.
    """
    errors: list[str] = []
    if not isinstance(engine_result, EngineAPIResult):
        return EngineMountBindingResult(False, None,
                                        ("engine_result must be EngineAPIResult",))
    if not engine_result.valid:
        return EngineMountBindingResult(False, None,
                                        ("Engine API result is not valid",))
    if not isinstance(expected_container_id, str) or not _CONTAINER_ID_RE.fullmatch(expected_container_id):
        errors.append("expected_container_id must be a full lowercase 64-character ID")
    if engine_result.container_id != expected_container_id:
        errors.append("Engine API result container ID does not match expected container ID")
    if not isinstance(engine_result.engine_id, str) or not engine_result.engine_id.strip():
        errors.append("Engine API result has no valid Engine ID")
    peer = engine_result.peer_identity
    if not isinstance(peer, EnginePeerIdentity):
        errors.append("Engine API result has no Engine peer identity")
    else:
        if isinstance(peer.pid, bool) or not isinstance(peer.pid, int) or peer.pid <= 0:
            errors.append("Engine peer PID is invalid")
        if isinstance(peer.start_time_ticks, bool) or not isinstance(peer.start_time_ticks, int) or peer.start_time_ticks <= 0:
            errors.append("Engine peer start time is invalid")
        if isinstance(peer.effective_uid, bool) or not isinstance(peer.effective_uid, int) or peer.effective_uid != 0:
            errors.append("Engine peer is not rootful")
        if isinstance(peer.effective_gid, bool) or not isinstance(peer.effective_gid, int) or peer.effective_gid < 0:
            errors.append("Engine peer effective GID is invalid")
        if not isinstance(peer.executable_path, str) or peer.executable_path not in SUPPORTED_DOCKER_EXECUTABLES:
            errors.append("Engine peer executable is outside the supported allowlist")
    if errors:
        return EngineMountBindingResult(False, None, tuple(errors))

    if not isinstance(engine_result.mounts, tuple):
        return EngineMountBindingResult(False, None,
                                        ("Engine API mounts must be an immutable tuple",))
    mounts = []
    for index, mount in enumerate(engine_result.mounts):
        from nginx_linux_engine_api import EngineMount
        if not isinstance(mount, EngineMount):
            return EngineMountBindingResult(False, None,
                                            (f"Engine mount record {index} has an unsupported shape",))
        mounts.append({
            "Type": mount.mount_type,
            "Source": mount.source,
            "Destination": mount.destination,
            "RW": mount.read_write,
        })

    mapping_result = resolve_bind_mount_mapping(
        expected_host_path, expected_runtime_path, mounts
    )
    if not mapping_result.valid or mapping_result.mapping is None:
        return EngineMountBindingResult(False, None, mapping_result.diagnostics)

    return EngineMountBindingResult(
        True,
        EngineMountBinding(
            engine_id=engine_result.engine_id,
            container_id=engine_result.container_id,
            engine_peer=peer,
            mapping=mapping_result.mapping,
        ),
        (),
    )
