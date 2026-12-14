#!/usr/bin/env python3
"""One bounded read-only transaction for local host/container path evidence.

The Engine session remains open while container metadata is collected and
the Engine-reported mount is bound to the host path. Host-side no-follow
collection then runs on the same local machine before peer/socket revalidation.
"""
from __future__ import annotations

import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from nginx_filesystem_collector import (
    FilesystemCollectionResult,
    collect_path_evidence,
)
from nginx_host_evidence import (
    BindMountEvidence,
    HostEvidenceEnvelope,
    HostEvidenceRequest,
    HostEvidenceValidation,
    MountNamespaceIdentity,
    MountInfoSnapshotEvidence,
    validate_host_evidence_envelope,
)
from nginx_linux_engine_filesystem import (
    EngineFilesystemCollectionResult,
    collect_container_path_on_open_engine_session,
)
from nginx_linux_engine_session import (
    EngineExecResult,
    EngineSessionOpenResult,
    open_verified_engine_session,
)
from nginx_linux_engine_mount_binding import (
    EngineMountBindingResult,
    bind_engine_mount_to_expected_paths,
)
from nginx_repeated_identity_gate import (
    RepeatedIdentityGateResult,
    compare_repeated_host_container_samples,
)
from nginx_linux_filesystem_profile import FilesystemProfile, inspect_filesystem_profile
from nginx_repeated_filesystem_profile_gate import (
    FilesystemProfileGateResult,
    compare_repeated_filesystem_profiles,
)
from nginx_linux_mountinfo_collector import read_host_mountinfo_snapshot, HostMountInfoSnapshot
import re
import os


def _read_host_namespace_identity() -> MountNamespaceIdentity:
    metadata = os.stat("/proc/self/ns/mnt")
    if (isinstance(metadata.st_dev, bool) or not isinstance(metadata.st_dev, int) or metadata.st_dev < 0
            or isinstance(metadata.st_ino, bool) or not isinstance(metadata.st_ino, int) or metadata.st_ino <= 0):
        raise OSError("host mount namespace identity is invalid")
    return MountNamespaceIdentity(metadata.st_dev, metadata.st_ino)


def _parse_container_mountinfo_snapshot(payload: bytes) -> HostMountInfoSnapshot:
    if not isinstance(payload, bytes):
        raise ValueError("snapshot must be bytes")
    if len(payload) > 256 * 1024 + 256:
        raise ValueError("snapshot exceeds the configured size limit")
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("snapshot is not UTF-8") from exc
    match = re.fullmatch(r"SMNS1 ([0-9]+) ([0-9]+)\n(.*)\nSMNS1-END ([0-9]+) ([0-9]+)\n?", text, re.DOTALL)
    if match is None:
        raise ValueError("snapshot framing is malformed")
    before = (int(match.group(1)), int(match.group(2)))
    after = (int(match.group(4)), int(match.group(5)))
    if before != after or before[1] <= 0:
        raise ValueError("namespace identity changed during mountinfo acquisition")
    mountinfo_text = match.group(3)
    if not mountinfo_text.strip() or "\x00" in mountinfo_text:
        raise ValueError("mountinfo is empty or contains NUL")
    return HostMountInfoSnapshot(before[0], before[1], mountinfo_text)


@dataclass(frozen=True)
class HostEvidenceTransactionResult:
    valid: bool
    request: HostEvidenceRequest | None
    envelope: HostEvidenceEnvelope | None
    validation: HostEvidenceValidation | None
    engine_result: Any | None
    mount_binding: EngineMountBindingResult | None
    diagnostics: tuple[str, ...]
    host_samples: tuple[Any, ...] = ()
    container_samples: tuple[Any, ...] = ()
    repeated_identity_gate: RepeatedIdentityGateResult | None = None
    host_profiles: tuple[FilesystemProfile, ...] = ()
    container_profiles: tuple[FilesystemProfile, ...] = ()
    filesystem_profile_gate: FilesystemProfileGateResult | None = None


def collect_local_host_evidence_transaction(
    *,
    socket_path: object,
    container_id: object,
    expected_host_id: object,
    expected_host_path: object,
    expected_runtime_path: object,
    expected_uid: int | None = None,
    expected_gid: int | None = None,
    reject_group_world_writable: bool = True,
    session_opener: Callable[..., EngineSessionOpenResult] = open_verified_engine_session,
    session_kwargs: dict[str, Any] | None = None,
    host_collector: Callable[..., FilesystemCollectionResult] = collect_path_evidence,
    host_mountinfo_snapshot_reader: Callable[[], HostMountInfoSnapshot] = read_host_mountinfo_snapshot,
    host_namespace_reader: Callable[[], MountNamespaceIdentity] = _read_host_namespace_identity,
) -> HostEvidenceTransactionResult:
    """Collect container and host metadata while one verified Engine session stays open.

    Host identity is a caller-provided label bound into the request/envelope;
    this first local profile does not cryptographically attest that label.
    The host collector executes locally in the same process/host that opened
    the direct Unix socket. Unsupported or incomplete evidence fails closed.
    """
    if not isinstance(expected_host_id, str) or not expected_host_id.strip():
        return HostEvidenceTransactionResult(
            False, None, None, None, None, None,
            ("expected_host_id must be a non-empty string",),
        )

    started_ns = time.monotonic_ns()
    diagnostics: list[str] = []
    opened: EngineSessionOpenResult | None = None
    session = None
    engine_result = None
    container_samples: list[Any] = []
    host_samples: list[Any] = []
    host_profiles: list[FilesystemProfile] = []
    container_profiles: list[FilesystemProfile] = []
    host_namespace_samples: list[MountNamespaceIdentity] = []
    container_namespace_samples: list[MountNamespaceIdentity] = []
    host_mountinfo_before_samples: list[MountInfoSnapshotEvidence] = []
    container_mountinfo_before_samples: list[MountInfoSnapshotEvidence] = []
    host_mountinfo_samples: list[MountInfoSnapshotEvidence] = []
    container_mountinfo_samples: list[MountInfoSnapshotEvidence] = []
    host_filesystem_namespace_samples: list[MountNamespaceIdentity] = []
    container_filesystem_namespace_samples: list[MountNamespaceIdentity] = []
    host_mount_id_samples: list[tuple[int, ...]] = []
    container_mount_id_samples: list[tuple[int, ...]] = []
    binding: EngineMountBindingResult | None = None
    repeated_gate: RepeatedIdentityGateResult | None = None
    profile_gate: FilesystemProfileGateResult | None = None

    try:
        opened = session_opener(socket_path, container_id, **(session_kwargs or {}))
    except Exception as exc:
        diagnostics.append(f"Engine session opener failed closed ({type(exc).__name__})")

    if not diagnostics:
        if not isinstance(opened, EngineSessionOpenResult) or not opened.valid or opened.session is None:
            diagnostics.extend(
                f"Engine session: {item}" for item in (
                    opened.diagnostics if isinstance(opened, EngineSessionOpenResult)
                    else ("verified Engine session opener returned an invalid result",)
                )
            )
        else:
            session = opened.session
            engine_result = opened.engine_result

    if session is not None and not diagnostics:
        # Keep the exact same verified Engine session open across both
        # independent container observations and both host observations.
        for sample_index in range(2):
            # Capture mount table immediately before the repeated container path walk.
            try:
                before_result = session.run_mountinfo_snapshot()
                if not isinstance(before_result, EngineExecResult) or not before_result.valid:
                    raise RuntimeError("container mountinfo before snapshot failed")
                before_snapshot = _parse_container_mountinfo_snapshot(before_result.stdout)
                before_identity = MountNamespaceIdentity(
                    before_snapshot.namespace_device, before_snapshot.namespace_inode
                )
                container_mountinfo_before_samples.append(
                    MountInfoSnapshotEvidence(before_identity, before_snapshot.mountinfo_text)
                )
            except Exception as exc:
                diagnostics.append(
                    f"container mountinfo before snapshot {sample_index + 1} failed closed ({type(exc).__name__})"
                )
                break

            container_result = collect_container_path_on_open_engine_session(
                session=session,
                path=expected_runtime_path,
                expected_uid=expected_uid,
                expected_gid=expected_gid,
                reject_group_world_writable=reject_group_world_writable,
            )
            if not container_result.valid or container_result.inspection is None:
                diagnostics.extend(
                    f"container filesystem sample {sample_index + 1}: {item}"
                    for item in container_result.diagnostics
                )
                if not container_result.diagnostics:
                    diagnostics.append(f"container filesystem sample {sample_index + 1} did not produce valid evidence")
                break
            if container_result.container_id != container_id:
                diagnostics.append("container filesystem sample returned a different container ID")
                break
            if container_result.engine_result != engine_result:
                diagnostics.append("Engine/container provenance changed between container samples")
                break
            if not isinstance(container_result.mount_namespace_samples, tuple) or len(container_result.mount_namespace_samples) != 2:
                diagnostics.append(f"container filesystem sample {sample_index + 1} lacks two namespace-bound walks")
                break
            container_filesystem_namespace_samples.extend(
                MountNamespaceIdentity(device, inode) for device, inode in container_result.mount_namespace_samples
            )
            if not isinstance(container_result.mount_id_samples, tuple) or len(container_result.mount_id_samples) != 2:
                diagnostics.append(f"container filesystem sample {sample_index + 1} lacks two mount-ID-bound walks")
                break
            container_mount_id_samples.extend(container_result.mount_id_samples)
            container_samples.append(container_result.inspection)

            try:
                snapshot_result = session.run_mountinfo_snapshot()
            except Exception as exc:
                diagnostics.append(f"container mountinfo snapshot {sample_index + 1} failed closed ({type(exc).__name__})")
                break
            if not isinstance(snapshot_result, EngineExecResult) or not snapshot_result.valid:
                if isinstance(snapshot_result, EngineExecResult):
                    diagnostics.extend(f"container mountinfo snapshot {sample_index + 1}: {item}" for item in snapshot_result.diagnostics)
                else:
                    diagnostics.append(f"container mountinfo snapshot {sample_index + 1} returned an invalid result")
                break
            try:
                container_snapshot = _parse_container_mountinfo_snapshot(snapshot_result.stdout)
            except (ValueError, TypeError) as exc:
                diagnostics.append(f"container mountinfo snapshot {sample_index + 1} failed closed ({type(exc).__name__})")
                break
            container_identity = MountNamespaceIdentity(container_snapshot.namespace_device, container_snapshot.namespace_inode)
            container_namespace_samples.append(container_identity)
            container_mountinfo_samples.append(MountInfoSnapshotEvidence(container_identity, container_snapshot.mountinfo_text))
            before_evidence = container_mountinfo_before_samples[sample_index]
            if (
                before_evidence.namespace_identity != container_identity
                or before_evidence.mountinfo_text != container_snapshot.mountinfo_text
            ):
                diagnostics.append(f"container mount table changed around filesystem sample {sample_index + 1}")
                break
            container_profiles.append(inspect_filesystem_profile(expected_runtime_path, container_snapshot.mountinfo_text))

            if sample_index == 0:
                binding = bind_engine_mount_to_expected_paths(
                    container_result.engine_result,
                    expected_container_id=container_id,
                    expected_host_path=expected_host_path,
                    expected_runtime_path=expected_runtime_path,
                )
                if not binding.valid or binding.binding is None:
                    diagnostics.extend(f"Engine mount binding: {item}" for item in binding.diagnostics)
                    if not binding.diagnostics:
                        diagnostics.append("Engine mount binding did not produce a valid mapping")
                    break

            if binding is None or binding.binding is None:
                diagnostics.append("Engine mount binding is unavailable for host sampling")
                break
            try:
                host_namespace_before = host_namespace_reader()
                host_snapshot_before = host_mountinfo_snapshot_reader()
                if not isinstance(host_snapshot_before, HostMountInfoSnapshot):
                    raise TypeError("host before snapshot reader returned an invalid result")
                host_before_identity = MountNamespaceIdentity(
                    host_snapshot_before.namespace_device, host_snapshot_before.namespace_inode
                )
                host_mountinfo_before_samples.append(
                    MountInfoSnapshotEvidence(host_before_identity, host_snapshot_before.mountinfo_text)
                )
                host_result = host_collector(
                    binding.binding.mapping.host_path,
                    expected_uid=expected_uid,
                    expected_gid=expected_gid,
                    reject_group_world_writable=reject_group_world_writable,
                )
            except Exception as exc:
                diagnostics.append(f"host filesystem sample {sample_index + 1} collector failed closed ({type(exc).__name__})")
                break
            try:
                host_namespace_after = host_namespace_reader()
            except Exception as exc:
                diagnostics.append(f"host filesystem namespace recheck failed closed ({type(exc).__name__})")
                break
            if host_namespace_before != host_namespace_after:
                diagnostics.append(f"host filesystem mount namespace changed during sample {sample_index + 1}")
                break
            host_filesystem_namespace_samples.append(host_namespace_before)
            if (
                not isinstance(host_result, FilesystemCollectionResult)
                or not host_result.valid
                or host_result.inspection is None
            ):
                if isinstance(host_result, FilesystemCollectionResult):
                    diagnostics.extend(
                        f"host filesystem sample {sample_index + 1}: {item}"
                        for item in host_result.diagnostics
                    )
                else:
                    diagnostics.append(f"host filesystem sample {sample_index + 1} collector returned an invalid result type")
                break
            if host_result.inspection.path != binding.binding.mapping.host_path:
                diagnostics.append(f"host filesystem sample {sample_index + 1} path does not match the Engine-derived host path")
                break
            host_samples.append(host_result.inspection)
            if not isinstance(host_result.mount_ids, tuple) or len(host_result.mount_ids) != len(host_result.inspection.components):
                diagnostics.append(f"host filesystem sample {sample_index + 1} lacks one kernel mount ID per path component")
                break
            host_mount_id_samples.append(host_result.mount_ids)

            try:
                host_snapshot = host_mountinfo_snapshot_reader()
                if not isinstance(host_snapshot, HostMountInfoSnapshot):
                    raise TypeError("host after snapshot reader returned an invalid result")
                host_identity = MountNamespaceIdentity(host_snapshot.namespace_device, host_snapshot.namespace_inode)
                host_namespace_samples.append(host_identity)
                host_mountinfo_samples.append(MountInfoSnapshotEvidence(host_identity, host_snapshot.mountinfo_text))
                if host_before_identity != host_identity or host_snapshot_before.mountinfo_text != host_snapshot.mountinfo_text:
                    diagnostics.append(f"host mount table changed around filesystem sample {sample_index + 1}")
                    break
            except Exception as exc:
                diagnostics.append(f"host mountinfo after snapshot {sample_index + 1} failed closed ({type(exc).__name__})")
                break
            host_profiles.append(inspect_filesystem_profile(binding.binding.mapping.host_path, host_snapshot.mountinfo_text))

        if not diagnostics and len(host_namespace_samples) == 2 and len(container_namespace_samples) == 2:
            for index in range(2):
                if host_filesystem_namespace_samples[index] != host_namespace_samples[index]:
                    diagnostics.append(f"host filesystem sample {index + 1} namespace does not match mountinfo snapshot")
                pair = container_filesystem_namespace_samples[index * 2:index * 2 + 2]
                if len(pair) != 2 or any(item != container_namespace_samples[index] for item in pair):
                    diagnostics.append(f"container filesystem sample {index + 1} namespace does not match mountinfo snapshot")
            if host_namespace_samples[0] != host_namespace_samples[1]:
                diagnostics.append("host mount namespace identity changed between observations")
            if container_namespace_samples[0] != container_namespace_samples[1]:
                diagnostics.append("container mount namespace identity changed between observations")

        if (
            not diagnostics and binding is not None and binding.binding is not None
            and len(container_samples) == 2 and len(host_samples) == 2
        ):
            profile_gate = compare_repeated_filesystem_profiles(
                host_profiles=tuple(host_profiles),
                container_profiles=tuple(container_profiles),
                expected_host_path=binding.binding.mapping.host_path,
                expected_container_path=binding.binding.mapping.runtime_path,
            )
            if profile_gate.status != "SUPPORTED":
                diagnostics.extend(f"filesystem profile gate: {item}" for item in profile_gate.diagnostics)
                if not profile_gate.diagnostics:
                    diagnostics.append(f"filesystem profile gate returned {profile_gate.status}")
            if not diagnostics:
                repeated_gate = compare_repeated_host_container_samples(
                    binding_result=binding,
                    host_samples=tuple(host_samples),
                    container_samples=tuple(container_samples),
                )
                if repeated_gate.status != "MATCHED":
                    diagnostics.extend(f"repeated identity gate: {item}" for item in repeated_gate.diagnostics)
                    if not repeated_gate.diagnostics:
                        diagnostics.append(f"repeated identity gate returned {repeated_gate.status}")

    close_diagnostics: tuple[str, ...] = ()
    if session is not None:
        try:
            close_diagnostics = session.close()
            diagnostics.extend(f"Engine session close: {item}" for item in close_diagnostics)
        except Exception as exc:
            diagnostics.append(f"Engine session close failed ({type(exc).__name__})")

    finished_ns = time.monotonic_ns()
    if (
        diagnostics or binding is None or binding.binding is None
        or len(container_samples) != 2 or len(host_samples) != 2
        or repeated_gate is None or repeated_gate.status != "MATCHED"
        or profile_gate is None or profile_gate.status != "SUPPORTED"
        or len(host_profiles) != 2 or len(container_profiles) != 2
        or len(host_namespace_samples) != 2 or len(container_namespace_samples) != 2
        or len(host_filesystem_namespace_samples) != 2 or len(container_filesystem_namespace_samples) != 4
        or len(host_mount_id_samples) != 2 or len(container_mount_id_samples) != 4
    ):
        return HostEvidenceTransactionResult(
            False, None, None, None, engine_result, binding, tuple(diagnostics),
            tuple(host_samples), tuple(container_samples), repeated_gate,
            tuple(host_profiles), tuple(container_profiles), profile_gate,
        )

    collection_id = str(uuid.uuid4())
    nonce = secrets.token_hex(32)
    request = HostEvidenceRequest(
        protocol_version=8,
        collection_id=collection_id,
        nonce=nonce,
        expected_host_id=expected_host_id.strip(),
        expected_engine_socket_path=socket_path,
        expected_container_id=container_id,
        expected_host_include_path=binding.binding.mapping.host_path,
        expected_runtime_include_path=binding.binding.mapping.runtime_path,
    )
    envelope = HostEvidenceEnvelope(
        protocol_version=8,
        collection_id=collection_id,
        nonce=nonce,
        host_id=expected_host_id.strip(),
        engine_socket_path=socket_path,
        engine_id=binding.binding.engine_id,
        engine_peer=binding.binding.engine_peer,
        container_id=binding.binding.container_id,
        mount=BindMountEvidence(
            mount_type="bind",
            source=binding.binding.mapping.mount_source,
            destination=binding.binding.mapping.mount_destination,
            read_write=binding.binding.mapping.read_write,
        ),
        host_include_path=binding.binding.mapping.host_path,
        runtime_include_path=binding.binding.mapping.runtime_path,
        host_filesystem_inspection=host_samples[0],
        container_filesystem_inspection=container_samples[0],
        host_filesystem_samples=tuple(host_samples),
        container_filesystem_samples=tuple(container_samples),
        host_filesystem_profiles=tuple(host_profiles),
        container_filesystem_profiles=tuple(container_profiles),
        host_mount_namespace_samples=tuple(host_namespace_samples),
        container_mount_namespace_samples=tuple(container_namespace_samples),
        host_mountinfo_before_samples=tuple(host_mountinfo_before_samples),
        container_mountinfo_before_samples=tuple(container_mountinfo_before_samples),
        host_mountinfo_samples=tuple(host_mountinfo_samples),
        container_mountinfo_samples=tuple(container_mountinfo_samples),
        host_filesystem_namespace_samples=tuple(host_filesystem_namespace_samples),
        container_filesystem_namespace_samples=tuple(container_filesystem_namespace_samples),
        host_mount_id_samples=tuple(host_mount_id_samples),
        container_mount_id_samples=tuple(container_mount_id_samples),
        collection_started_monotonic_ns=started_ns,
        collection_finished_monotonic_ns=finished_ns,
    )
    validation = validate_host_evidence_envelope(request, envelope)
    if not validation.valid:
        diagnostics.extend(f"evidence envelope: {item}" for item in validation.diagnostics)
    return HostEvidenceTransactionResult(
        validation.valid, request, envelope, validation, engine_result,
        binding, tuple(diagnostics), tuple(host_samples), tuple(container_samples),
        repeated_gate, tuple(host_profiles), tuple(container_profiles), profile_gate,
    )
