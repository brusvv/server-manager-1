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
from nginx_linux_mountinfo_collector import read_host_mountinfo
import os
import re


def read_host_mount_namespace_identity() -> MountNamespaceIdentity:
    """Read the current host mount namespace object identity via /proc."""
    metadata = os.stat("/proc/self/ns/mnt")
    if (isinstance(metadata.st_dev, bool) or not isinstance(metadata.st_dev, int) or metadata.st_dev < 0
            or isinstance(metadata.st_ino, bool) or not isinstance(metadata.st_ino, int) or metadata.st_ino <= 0):
        raise OSError("host mount namespace stat returned an invalid identity")
    return MountNamespaceIdentity(metadata.st_dev, metadata.st_ino)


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
    host_mountinfo_reader: Callable[[], str] = read_host_mountinfo,
    host_mount_namespace_reader: Callable[[], MountNamespaceIdentity] = read_host_mount_namespace_identity,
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
            container_samples.append(container_result.inspection)

            namespace_result = session.run_mount_namespace_identity()
            if not isinstance(namespace_result, EngineExecResult) or not namespace_result.valid:
                diagnostics.append(f"container mount namespace sample {sample_index + 1} failed closed")
                break
            try:
                namespace_text = namespace_result.stdout.decode("ascii")
                match = re.fullmatch(r"([0-9]+) ([0-9]+)\n?", namespace_text)
                if match is None:
                    raise ValueError("malformed namespace stat output")
                container_namespace_samples.append(MountNamespaceIdentity(int(match.group(1)), int(match.group(2))))
                host_namespace_samples.append(host_mount_namespace_reader())
            except (UnicodeDecodeError, ValueError, OSError, TypeError) as exc:
                diagnostics.append(f"mount namespace sample {sample_index + 1} failed closed ({type(exc).__name__})")
                break

            try:
                mountinfo_result = session.run_mountinfo()
            except Exception as exc:
                diagnostics.append(
                    f"container mountinfo sample {sample_index + 1} failed closed ({type(exc).__name__})"
                )
                break
            if (
                not isinstance(mountinfo_result, EngineExecResult)
                or not mountinfo_result.valid
                or not isinstance(mountinfo_result.stdout, bytes)
            ):
                if isinstance(mountinfo_result, EngineExecResult):
                    diagnostics.extend(
                        f"container mountinfo sample {sample_index + 1}: {item}"
                        for item in mountinfo_result.diagnostics
                    )
                else:
                    diagnostics.append(f"container mountinfo sample {sample_index + 1} returned an invalid result")
                break
            try:
                container_mountinfo = mountinfo_result.stdout.decode("utf-8")
            except UnicodeDecodeError:
                diagnostics.append(f"container mountinfo sample {sample_index + 1} is not valid UTF-8")
                break
            container_profiles.append(
                inspect_filesystem_profile(expected_runtime_path, container_mountinfo)
            )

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
                host_result = host_collector(
                    binding.binding.mapping.host_path,
                    expected_uid=expected_uid,
                    expected_gid=expected_gid,
                    reject_group_world_writable=reject_group_world_writable,
                )
            except Exception as exc:
                diagnostics.append(f"host filesystem sample {sample_index + 1} collector failed closed ({type(exc).__name__})")
                break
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

            try:
                host_mountinfo = host_mountinfo_reader()
            except Exception as exc:
                diagnostics.append(
                    f"host mountinfo sample {sample_index + 1} failed closed ({type(exc).__name__})"
                )
                break
            host_profiles.append(
                inspect_filesystem_profile(binding.binding.mapping.host_path, host_mountinfo)
            )

        if not diagnostics and len(host_namespace_samples) == 2 and len(container_namespace_samples) == 2:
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
    ):
        return HostEvidenceTransactionResult(
            False, None, None, None, engine_result, binding, tuple(diagnostics),
            tuple(host_samples), tuple(container_samples), repeated_gate,
            tuple(host_profiles), tuple(container_profiles), profile_gate,
        )

    collection_id = str(uuid.uuid4())
    nonce = secrets.token_hex(32)
    request = HostEvidenceRequest(
        protocol_version=4,
        collection_id=collection_id,
        nonce=nonce,
        expected_host_id=expected_host_id.strip(),
        expected_engine_socket_path=socket_path,
        expected_container_id=container_id,
        expected_host_include_path=binding.binding.mapping.host_path,
        expected_runtime_include_path=binding.binding.mapping.runtime_path,
    )
    envelope = HostEvidenceEnvelope(
        protocol_version=4,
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
