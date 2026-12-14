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
    validate_host_evidence_envelope,
)
from nginx_linux_engine_filesystem import (
    EngineFilesystemCollectionResult,
    collect_container_path_on_open_engine_session,
)
from nginx_linux_engine_session import (
    EngineSessionOpenResult,
    open_verified_engine_session,
)
from nginx_linux_engine_mount_binding import (
    EngineMountBindingResult,
    bind_engine_mount_to_expected_paths,
)


@dataclass(frozen=True)
class HostEvidenceTransactionResult:
    valid: bool
    request: HostEvidenceRequest | None
    envelope: HostEvidenceEnvelope | None
    validation: HostEvidenceValidation | None
    engine_result: Any | None
    mount_binding: EngineMountBindingResult | None
    diagnostics: tuple[str, ...]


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
    container_result: EngineFilesystemCollectionResult | None = None
    binding: EngineMountBindingResult | None = None
    host_result: FilesystemCollectionResult | None = None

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
        container_result = collect_container_path_on_open_engine_session(
            session=session,
            path=expected_runtime_path,
            expected_uid=expected_uid,
            expected_gid=expected_gid,
            reject_group_world_writable=reject_group_world_writable,
        )
        if not container_result.valid or container_result.inspection is None:
            diagnostics.extend(
                f"container filesystem: {item}" for item in container_result.diagnostics
            )
            if not container_result.diagnostics:
                diagnostics.append("container filesystem collection did not produce valid evidence")

    if session is not None and not diagnostics and container_result is not None:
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

    if session is not None and not diagnostics and binding is not None and binding.binding is not None:
        try:
            host_result = host_collector(
                binding.binding.mapping.host_path,
                expected_uid=expected_uid,
                expected_gid=expected_gid,
                reject_group_world_writable=reject_group_world_writable,
            )
        except Exception as exc:
            diagnostics.append(f"host filesystem collector failed closed ({type(exc).__name__})")
        else:
            if (
                not isinstance(host_result, FilesystemCollectionResult)
                or not host_result.valid
                or host_result.inspection is None
            ):
                if isinstance(host_result, FilesystemCollectionResult):
                    diagnostics.extend(
                        f"host filesystem: {item}" for item in host_result.diagnostics
                    )
                else:
                    diagnostics.append("host filesystem collector returned an invalid result type")
            elif host_result.inspection.path != binding.binding.mapping.host_path:
                diagnostics.append("host filesystem inspection path does not match the Engine-derived host path")

    close_diagnostics: tuple[str, ...] = ()
    if session is not None:
        try:
            close_diagnostics = session.close()
            diagnostics.extend(f"Engine session close: {item}" for item in close_diagnostics)
        except Exception as exc:
            diagnostics.append(f"Engine session close failed ({type(exc).__name__})")

    finished_ns = time.monotonic_ns()
    if diagnostics or container_result is None or binding is None or binding.binding is None or host_result is None:
        return HostEvidenceTransactionResult(
            False, None, None, None, engine_result, binding, tuple(diagnostics)
        )

    collection_id = str(uuid.uuid4())
    nonce = secrets.token_hex(32)
    request = HostEvidenceRequest(
        protocol_version=1,
        collection_id=collection_id,
        nonce=nonce,
        expected_host_id=expected_host_id.strip(),
        expected_engine_socket_path=socket_path,
        expected_container_id=container_id,
        expected_host_include_path=binding.binding.mapping.host_path,
        expected_runtime_include_path=binding.binding.mapping.runtime_path,
    )
    envelope = HostEvidenceEnvelope(
        protocol_version=1,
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
        host_filesystem_inspection=host_result.inspection,
        container_filesystem_inspection=container_result.inspection,
        collection_started_monotonic_ns=started_ns,
        collection_finished_monotonic_ns=finished_ns,
    )
    validation = validate_host_evidence_envelope(request, envelope)
    if not validation.valid:
        diagnostics.extend(f"evidence envelope: {item}" for item in validation.diagnostics)
    return HostEvidenceTransactionResult(
        validation.valid, request, envelope, validation, engine_result,
        binding, tuple(diagnostics),
    )
