#!/usr/bin/env python3
"""Pure comparison of host/container device+inode pairs beneath one bind mount.

A MATCHED result means only that the aligned stat identity pairs are equal.
It is consistency evidence, not cryptographic proof, atomicity, or apply
authorization. Filesystem-profile suitability remains an external prerequisite.
"""
from __future__ import annotations

import posixpath
from dataclasses import dataclass

from nginx_filesystem_inspector import FilesystemInspection, inspect_path_evidence
from nginx_linux_engine_mount_binding import EngineMountBindingResult


MATCHED = "MATCHED"
MISMATCHED = "MISMATCHED"
INDETERMINATE = "INDETERMINATE"


@dataclass(frozen=True)
class ComponentIdentityComparison:
    relative_path: str
    host_path: str
    runtime_path: str
    host_device: int
    host_inode: int
    container_device: int
    container_inode: int
    matched: bool


@dataclass(frozen=True)
class HostContainerIdentityComparison:
    status: str
    engine_id: str | None
    container_id: str | None
    compared_components: tuple[ComponentIdentityComparison, ...]
    diagnostics: tuple[str, ...]


def _valid_pair_value(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _revalidate_inspection(inspection: object, label: str) -> tuple[FilesystemInspection | None, tuple[str, ...]]:
    if not isinstance(inspection, FilesystemInspection):
        return None, (f"{label} must be FilesystemInspection",)
    if not inspection.valid:
        return None, (f"{label} is not valid",)
    observations = []
    for component in inspection.components:
        observations.append({
            "path": component.path,
            "kind": component.kind,
            "mode": component.mode,
            "uid": component.uid,
            "gid": component.gid,
            "device": component.device,
            "inode": component.inode,
            "is_symlink": component.is_symlink,
        })
    # Revalidate structural chain/symlink/leaf shape, but do not reapply
    # ownership or writable-mode policy as an identity criterion.
    checked = inspect_path_evidence(
        inspection.path, observations, reject_group_world_writable=False
    )
    if not checked.valid:
        return None, tuple(f"{label}: {item}" for item in checked.diagnostics)
    return checked, ()


def _component_index(inspection: FilesystemInspection, path: str) -> int | None:
    indices = [i for i, component in enumerate(inspection.components)
               if component.path == path]
    return indices[0] if len(indices) == 1 else None


def compare_host_container_bind_mount_identity(
    *,
    binding_result: object,
    host_inspection: object,
    container_inspection: object,
) -> HostContainerIdentityComparison:
    """Compare exact (st_dev, st_ino) pairs along one Engine-bound path suffix.

    Absolute-path ancestors above the bind mount source/destination are
    intentionally excluded. The mount root itself and each descendant
    component through the target are compared in relative-path order.
    """
    if not isinstance(binding_result, EngineMountBindingResult):
        return HostContainerIdentityComparison(
            INDETERMINATE, None, None, (),
            ("binding_result must be EngineMountBindingResult",),
        )
    if not binding_result.valid or binding_result.binding is None:
        return HostContainerIdentityComparison(
            INDETERMINATE, None, None, (),
            ("Engine mount binding is not valid",) + binding_result.diagnostics,
        )
    binding = binding_result.binding
    mapping = binding.mapping

    host, host_errors = _revalidate_inspection(host_inspection, "host inspection")
    container, container_errors = _revalidate_inspection(
        container_inspection, "container inspection"
    )
    if host_errors or container_errors:
        return HostContainerIdentityComparison(
            INDETERMINATE, binding.engine_id, binding.container_id, (),
            host_errors + container_errors,
        )
    if host.path != mapping.host_path:
        return HostContainerIdentityComparison(
            INDETERMINATE, binding.engine_id, binding.container_id, (),
            ("host inspection path does not match Engine-derived host path",),
        )
    if container.path != mapping.runtime_path:
        return HostContainerIdentityComparison(
            INDETERMINATE, binding.engine_id, binding.container_id, (),
            ("container inspection path does not match Engine-derived runtime path",),
        )

    try:
        if posixpath.commonpath((mapping.mount_source, mapping.host_path)) != mapping.mount_source:
            raise ValueError
        if posixpath.commonpath((mapping.mount_destination, mapping.runtime_path)) != mapping.mount_destination:
            raise ValueError
        host_relative = posixpath.relpath(mapping.host_path, mapping.mount_source)
        runtime_relative = posixpath.relpath(mapping.runtime_path, mapping.mount_destination)
    except ValueError:
        return HostContainerIdentityComparison(
            INDETERMINATE, binding.engine_id, binding.container_id, (),
            ("expected paths are not contained beneath the Engine bind mount roots",),
        )
    if host_relative != runtime_relative or host_relative != mapping.relative_path:
        return HostContainerIdentityComparison(
            INDETERMINATE, binding.engine_id, binding.container_id, (),
            ("host/runtime paths do not share the exact Engine-derived relative suffix",),
        )

    host_root_index = _component_index(host, mapping.mount_source)
    container_root_index = _component_index(container, mapping.mount_destination)
    if host_root_index is None or container_root_index is None:
        return HostContainerIdentityComparison(
            INDETERMINATE, binding.engine_id, binding.container_id, (),
            ("bind mount root is missing or duplicated in a filesystem inspection",),
        )

    host_components = host.components[host_root_index:]
    container_components = container.components[container_root_index:]
    if len(host_components) != len(container_components):
        return HostContainerIdentityComparison(
            INDETERMINATE, binding.engine_id, binding.container_id, (),
            ("aligned bind-mount component chains have different lengths",),
        )

    comparisons: list[ComponentIdentityComparison] = []
    mismatches: list[str] = []
    for index, (host_component, container_component) in enumerate(
        zip(host_components, container_components)
    ):
        host_relative_component = (
            "." if index == 0 else posixpath.relpath(host_component.path, mapping.mount_source)
        )
        container_relative_component = (
            "." if index == 0 else posixpath.relpath(container_component.path, mapping.mount_destination)
        )
        if host_relative_component != container_relative_component:
            return HostContainerIdentityComparison(
                INDETERMINATE, binding.engine_id, binding.container_id,
                tuple(comparisons),
                (f"aligned component {index} has different relative paths",),
            )
        if host_component.is_symlink or container_component.is_symlink:
            return HostContainerIdentityComparison(
                INDETERMINATE, binding.engine_id, binding.container_id,
                tuple(comparisons),
                (f"aligned component {host_relative_component!r} contains a symlink",),
            )
        if host_component.kind != container_component.kind:
            mismatches.append(
                f"component {host_relative_component!r} has different object kinds"
            )
        values = (
            host_component.device, host_component.inode,
            container_component.device, container_component.inode,
        )
        if not all(_valid_pair_value(value) for value in values):
            return HostContainerIdentityComparison(
                INDETERMINATE, binding.engine_id, binding.container_id,
                tuple(comparisons),
                (f"component {host_relative_component!r} has invalid device/inode metadata",),
            )
        matched = (
            host_component.device == container_component.device
            and host_component.inode == container_component.inode
        )
        comparisons.append(ComponentIdentityComparison(
            relative_path=host_relative_component,
            host_path=host_component.path,
            runtime_path=container_component.path,
            host_device=host_component.device,
            host_inode=host_component.inode,
            container_device=container_component.device,
            container_inode=container_component.inode,
            matched=matched,
        ))
        if not matched:
            mismatches.append(
                f"component {host_relative_component!r} has a different (st_dev, st_ino) pair"
            )

    if mismatches:
        return HostContainerIdentityComparison(
            MISMATCHED, binding.engine_id, binding.container_id,
            tuple(comparisons), tuple(mismatches),
        )
    return HostContainerIdentityComparison(
        MATCHED, binding.engine_id, binding.container_id, tuple(comparisons), (),
    )
