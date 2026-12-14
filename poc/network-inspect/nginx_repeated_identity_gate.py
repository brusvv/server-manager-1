#!/usr/bin/env python3
"""Pure gate for repeated host/container bind-mount identity observations.

The caller supplies two independent host observations and two independent
container observations. Every cross-pair must match. This module performs no
collection, I/O, or authorization.
"""
from __future__ import annotations

from dataclasses import dataclass

from nginx_filesystem_inspector import FilesystemInspection
from nginx_linux_engine_mount_binding import EngineMountBindingResult
from nginx_host_container_identity import (
    INDETERMINATE, MATCHED, MISMATCHED,
    HostContainerIdentityComparison,
    compare_host_container_bind_mount_identity,
)


@dataclass(frozen=True)
class RepeatedIdentityGateResult:
    status: str
    engine_id: str | None
    container_id: str | None
    comparisons: tuple[HostContainerIdentityComparison, ...]
    diagnostics: tuple[str, ...]


def compare_repeated_host_container_samples(
    *, binding_result: object, host_samples: object, container_samples: object,
) -> RepeatedIdentityGateResult:
    """Require two valid samples per side and all four cross-pairs to MATCH."""
    if not isinstance(binding_result, EngineMountBindingResult):
        return RepeatedIdentityGateResult(
            INDETERMINATE, None, None, (),
            ("binding_result must be EngineMountBindingResult",),
        )
    binding = binding_result.binding
    engine_id = binding.engine_id if binding is not None else None
    container_id = binding.container_id if binding is not None else None
    if not isinstance(host_samples, (tuple, list)) or len(host_samples) != 2:
        return RepeatedIdentityGateResult(
            INDETERMINATE, engine_id, container_id, (),
            ("exactly two host filesystem samples are required",),
        )
    if not isinstance(container_samples, (tuple, list)) or len(container_samples) != 2:
        return RepeatedIdentityGateResult(
            INDETERMINATE, engine_id, container_id, (),
            ("exactly two container filesystem samples are required",),
        )
    if any(not isinstance(item, FilesystemInspection) for item in host_samples):
        return RepeatedIdentityGateResult(
            INDETERMINATE, engine_id, container_id, (),
            ("host samples must contain FilesystemInspection records",),
        )
    if any(not isinstance(item, FilesystemInspection) for item in container_samples):
        return RepeatedIdentityGateResult(
            INDETERMINATE, engine_id, container_id, (),
            ("container samples must contain FilesystemInspection records",),
        )

    comparisons: list[HostContainerIdentityComparison] = []
    for hi, host_sample in enumerate(host_samples):
        for ci, container_sample in enumerate(container_samples):
            result = compare_host_container_bind_mount_identity(
                binding_result=binding_result,
                host_inspection=host_sample,
                container_inspection=container_sample,
            )
            comparisons.append(result)
            if result.status == INDETERMINATE:
                return RepeatedIdentityGateResult(
                    INDETERMINATE, engine_id, container_id, tuple(comparisons),
                    (f"cross-sample host[{hi}] vs container[{ci}] is indeterminate",
                     *result.diagnostics),
                )
            if result.status == MISMATCHED:
                return RepeatedIdentityGateResult(
                    MISMATCHED, engine_id, container_id, tuple(comparisons),
                    (f"cross-sample host[{hi}] vs container[{ci}] mismatched",
                     *result.diagnostics),
                )
    if len(comparisons) != 4 or any(item.status != MATCHED for item in comparisons):
        return RepeatedIdentityGateResult(
            INDETERMINATE, engine_id, container_id, tuple(comparisons),
            ("all four host/container cross-sample comparisons must be MATCHED",),
        )
    return RepeatedIdentityGateResult(MATCHED, engine_id, container_id, tuple(comparisons), ())
