#!/usr/bin/env python3
"""Pure gate for repeated host/container mountinfo filesystem profiles."""
from __future__ import annotations

from dataclasses import dataclass

from nginx_linux_filesystem_profile import (
    INDETERMINATE, SUPPORTED, UNSUPPORTED,
    FilesystemProfile, compare_filesystem_profiles,
)

PROFILE_MISMATCHED = "MISMATCHED"


@dataclass(frozen=True)
class FilesystemProfileGateResult:
    status: str
    host_profiles: tuple[FilesystemProfile, ...]
    container_profiles: tuple[FilesystemProfile, ...]
    cross_comparisons: tuple[FilesystemProfile, ...]
    diagnostics: tuple[str, ...]


def _same_mount_snapshot(first: FilesystemProfile, second: FilesystemProfile) -> bool:
    """Require the resolved target mount identity to remain stable per namespace."""
    return (
        first.path == second.path
        and first.status == second.status
        and first.mount_id == second.mount_id
        and first.major_minor == second.major_minor
        and first.filesystem_type == second.filesystem_type
        and first.mountpoint == second.mountpoint
    )


def compare_repeated_filesystem_profiles(*, host_profiles: object, container_profiles: object,
                                         expected_host_path: object, expected_container_path: object) -> FilesystemProfileGateResult:
    """Require stable supported target mounts and all four supported cross-pairs."""
    if not isinstance(host_profiles, (tuple, list)) or len(host_profiles) != 2:
        return FilesystemProfileGateResult(INDETERMINATE, (), (), (),
                                           ("exactly two host filesystem profiles are required",))
    if not isinstance(container_profiles, (tuple, list)) or len(container_profiles) != 2:
        return FilesystemProfileGateResult(INDETERMINATE, tuple(host_profiles), (), (),
                                           ("exactly two container filesystem profiles are required",))
    if any(not isinstance(item, FilesystemProfile) for item in (*host_profiles, *container_profiles)):
        return FilesystemProfileGateResult(INDETERMINATE, tuple(host_profiles), tuple(container_profiles), (),
                                           ("all samples must be FilesystemProfile records",))

    hosts, containers = tuple(host_profiles), tuple(container_profiles)
    if any(item.path != expected_host_path for item in hosts):
        return FilesystemProfileGateResult(INDETERMINATE, hosts, containers, (),
                                           ("host profile path differs from Engine-derived host path",))
    if any(item.path != expected_container_path for item in containers):
        return FilesystemProfileGateResult(INDETERMINATE, hosts, containers, (),
                                           ("container profile path differs from Engine-derived runtime path",))

    for side, samples in (("host", hosts), ("container", containers)):
        for index, profile in enumerate(samples):
            if profile.status == UNSUPPORTED:
                return FilesystemProfileGateResult(UNSUPPORTED, hosts, containers, (),
                                                   (f"{side} profile {index + 1} is UNSUPPORTED", *profile.diagnostics))
            if profile.status != SUPPORTED:
                return FilesystemProfileGateResult(INDETERMINATE, hosts, containers, (),
                                                   (f"{side} profile {index + 1} is not SUPPORTED", *profile.diagnostics))

    if not _same_mount_snapshot(hosts[0], hosts[1]):
        return FilesystemProfileGateResult(PROFILE_MISMATCHED, hosts, containers, (),
                                           ("host target mount identity changed between samples",))
    if not _same_mount_snapshot(containers[0], containers[1]):
        return FilesystemProfileGateResult(PROFILE_MISMATCHED, hosts, containers, (),
                                           ("container target mount identity changed between samples",))

    comparisons = []
    for host_index, host_profile in enumerate(hosts):
        for container_index, container_profile in enumerate(containers):
            comparison = compare_filesystem_profiles(host_profile, container_profile)
            comparisons.append(comparison)
            if comparison.status != SUPPORTED:
                return FilesystemProfileGateResult(INDETERMINATE, hosts, containers, tuple(comparisons),
                                                   (f"host[{host_index}] and container[{container_index}] profiles are incompatible",
                                                    *comparison.diagnostics))
    if len(comparisons) != 4:
        return FilesystemProfileGateResult(INDETERMINATE, hosts, containers, tuple(comparisons),
                                           ("all four host/container profile cross-pairs are required",))
    return FilesystemProfileGateResult(SUPPORTED, hosts, containers, tuple(comparisons), ())
