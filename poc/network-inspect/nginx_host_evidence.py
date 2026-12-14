#!/usr/bin/env python3
"""Pure schema and binding validation for host/container evidence envelopes.

This module performs no socket, process, Docker, clock, filesystem, or
cryptographic operations. A valid envelope is structurally consistent
caller-supplied evidence; it is NOT daemon-locality proof, authentication,
freshness proof, or authorization to apply configuration.
"""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass

from nginx_filesystem_inspector import FilesystemInspection
from nginx_linux_filesystem_profile import FilesystemProfile, inspect_filesystem_profile
from nginx_repeated_filesystem_profile_gate import compare_repeated_filesystem_profiles
from nginx_linux_filesystem_profile import parse_mountinfo, resolve_mount

_CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_NONCE_RE = re.compile(r"^[0-9a-f]{64}$")
_COLLECTION_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)


@dataclass(frozen=True)
class HostEvidenceRequest:
    protocol_version: int
    collection_id: str
    nonce: str
    expected_host_id: str
    expected_engine_socket_path: str
    expected_container_id: str
    expected_host_include_path: str
    expected_runtime_include_path: str


@dataclass(frozen=True)
class EnginePeerIdentity:
    pid: int
    start_time_ticks: int
    effective_uid: int
    effective_gid: int
    executable_path: str


@dataclass(frozen=True)
class BindMountEvidence:
    mount_type: str
    source: str
    destination: str
    read_write: bool


@dataclass(frozen=True)
class MountNamespaceIdentity:
    device: int
    inode: int


@dataclass(frozen=True)
class MountInfoSnapshotEvidence:
    namespace_identity: MountNamespaceIdentity
    mountinfo_text: str


@dataclass(frozen=True)
class HostEvidenceEnvelope:
    protocol_version: int
    collection_id: str
    nonce: str
    host_id: str
    engine_socket_path: str
    engine_id: str
    engine_peer: EnginePeerIdentity
    container_id: str
    mount: BindMountEvidence
    host_include_path: str
    runtime_include_path: str
    host_filesystem_inspection: FilesystemInspection
    container_filesystem_inspection: FilesystemInspection
    host_filesystem_samples: tuple[FilesystemInspection, ...]
    container_filesystem_samples: tuple[FilesystemInspection, ...]
    host_filesystem_profiles: tuple[FilesystemProfile, ...]
    container_filesystem_profiles: tuple[FilesystemProfile, ...]
    host_mount_namespace_samples: tuple[MountNamespaceIdentity, ...]
    container_mount_namespace_samples: tuple[MountNamespaceIdentity, ...]
    host_mountinfo_before_samples: tuple[MountInfoSnapshotEvidence, ...]
    container_mountinfo_before_samples: tuple[MountInfoSnapshotEvidence, ...]
    host_mountinfo_samples: tuple[MountInfoSnapshotEvidence, ...]
    container_mountinfo_samples: tuple[MountInfoSnapshotEvidence, ...]
    host_filesystem_namespace_samples: tuple[MountNamespaceIdentity, ...]
    container_filesystem_namespace_samples: tuple[MountNamespaceIdentity, ...]
    host_mount_id_samples: tuple[tuple[int, ...], ...]
    container_mount_id_samples: tuple[tuple[int, ...], ...]
    collection_started_monotonic_ns: int
    collection_finished_monotonic_ns: int


@dataclass(frozen=True)
class HostEvidenceValidation:
    valid: bool
    diagnostics: tuple[str, ...]


def _normalized_absolute_path(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and value.startswith("/")
        and value != "/"
        and posixpath.normpath(value) == value
        and "\\" not in value
        and all(part not in ("", ".", "..") for part in value.split("/")[1:])
    )


def _nonempty_string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _nonnegative_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _derive_host_path(source: str, destination: str, runtime_path: str) -> str | None:
    """Derive a host path only when runtime_path is inside destination."""
    try:
        if posixpath.commonpath((destination, runtime_path)) != destination:
            return None
    except ValueError:
        return None
    if runtime_path == destination:
        return source
    suffix = posixpath.relpath(runtime_path, destination)
    if suffix in (".", "..") or suffix.startswith("../"):
        return None
    return posixpath.normpath(posixpath.join(source, suffix))


def validate_host_evidence_envelope(
    request: object,
    envelope: object,
) -> HostEvidenceValidation:
    """Validate schema and request/evidence binding without trusting evidence.

    This validator deliberately does not authenticate the sender, prove that
    the Engine is local, verify process identity against /proc, prove evidence
    freshness, or compare host/container inode values. Those are separate
    collection and trust gates.
    """
    errors: list[str] = []
    if not isinstance(request, HostEvidenceRequest):
        return HostEvidenceValidation(False, ("request must be HostEvidenceRequest",))
    if not isinstance(envelope, HostEvidenceEnvelope):
        return HostEvidenceValidation(False, ("envelope must be HostEvidenceEnvelope",))

    if request.protocol_version != 8 or isinstance(request.protocol_version, bool):
        errors.append("request protocol_version must be integer 8")
    if envelope.protocol_version != 8 or isinstance(envelope.protocol_version, bool):
        errors.append("envelope protocol_version must be integer 8")

    if not isinstance(request.collection_id, str) or not _COLLECTION_ID_RE.fullmatch(request.collection_id):
        errors.append("request collection_id must be a canonical lowercase UUID")
    if envelope.collection_id != request.collection_id:
        errors.append("collection_id does not match request")
    if not isinstance(request.nonce, str) or not _NONCE_RE.fullmatch(request.nonce):
        errors.append("request nonce must be 64 lowercase hexadecimal characters")
    if envelope.nonce != request.nonce:
        errors.append("nonce does not match request")

    if not _nonempty_string(request.expected_host_id):
        errors.append("request expected_host_id must be non-empty")
    if envelope.host_id != request.expected_host_id:
        errors.append("host_id does not match request")
    if not _normalized_absolute_path(request.expected_engine_socket_path):
        errors.append("request expected_engine_socket_path must be a normalized absolute path")
    if envelope.engine_socket_path != request.expected_engine_socket_path:
        errors.append("engine_socket_path does not match request")

    if not isinstance(request.expected_container_id, str) or not _CONTAINER_ID_RE.fullmatch(request.expected_container_id):
        errors.append("request expected_container_id must be a full lowercase 64-character ID")
    if envelope.container_id != request.expected_container_id:
        errors.append("container_id does not match request")

    for label, path in (
        ("request expected_host_include_path", request.expected_host_include_path),
        ("request expected_runtime_include_path", request.expected_runtime_include_path),
        ("envelope host_include_path", envelope.host_include_path),
        ("envelope runtime_include_path", envelope.runtime_include_path),
    ):
        if not _normalized_absolute_path(path):
            errors.append(f"{label} must be a normalized absolute non-root path")

    if envelope.host_include_path != request.expected_host_include_path:
        errors.append("host_include_path does not match request")
    if envelope.runtime_include_path != request.expected_runtime_include_path:
        errors.append("runtime_include_path does not match request")

    if not _nonempty_string(envelope.engine_id):
        errors.append("engine_id must be a non-empty string")

    peer = envelope.engine_peer
    if not isinstance(peer, EnginePeerIdentity):
        errors.append("engine_peer must be EnginePeerIdentity")
    else:
        if not _positive_int(peer.pid):
            errors.append("engine_peer.pid must be a positive integer")
        if not _positive_int(peer.start_time_ticks):
            errors.append("engine_peer.start_time_ticks must be a positive integer")
        if not _nonnegative_int(peer.effective_uid):
            errors.append("engine_peer.effective_uid must be a non-negative integer")
        if not _nonnegative_int(peer.effective_gid):
            errors.append("engine_peer.effective_gid must be a non-negative integer")
        if not _normalized_absolute_path(peer.executable_path):
            errors.append("engine_peer.executable_path must be a normalized absolute path")

    mount = envelope.mount
    if not isinstance(mount, BindMountEvidence):
        errors.append("mount must be BindMountEvidence")
    else:
        if mount.mount_type != "bind":
            errors.append("mount.mount_type must be 'bind'")
        if not _normalized_absolute_path(mount.source):
            errors.append("mount.source must be a normalized absolute non-root path")
        if not _normalized_absolute_path(mount.destination):
            errors.append("mount.destination must be a normalized absolute non-root path")
        if not isinstance(mount.read_write, bool):
            errors.append("mount.read_write must be a boolean")
        if (
            _normalized_absolute_path(mount.source)
            and _normalized_absolute_path(mount.destination)
            and _normalized_absolute_path(envelope.runtime_include_path)
        ):
            derived = _derive_host_path(
                mount.source, mount.destination, envelope.runtime_include_path
            )
            if derived is None:
                errors.append("runtime_include_path is outside the bind mount destination")
            elif derived != envelope.host_include_path:
                errors.append(
                    "host_include_path is not the path derived from bind mount source/destination"
                )

    for label, inspection, expected_path in (
        (
            "host_filesystem_inspection",
            envelope.host_filesystem_inspection,
            envelope.host_include_path,
        ),
        (
            "container_filesystem_inspection",
            envelope.container_filesystem_inspection,
            envelope.runtime_include_path,
        ),
    ):
        if not isinstance(inspection, FilesystemInspection):
            errors.append(f"{label} must be FilesystemInspection")
            continue
        if not inspection.valid:
            errors.append(f"{label} is not valid")
        if inspection.path != expected_path:
            errors.append(f"{label}.path does not match its expected path")



    for label, samples, first_inspection in (
        ("host_filesystem_samples", envelope.host_filesystem_samples,
         envelope.host_filesystem_inspection),
        ("container_filesystem_samples", envelope.container_filesystem_samples,
         envelope.container_filesystem_inspection),
    ):
        if not isinstance(samples, tuple) or len(samples) != 2:
            errors.append(f"{label} must contain exactly two immutable samples")
        elif any(not isinstance(item, FilesystemInspection) or not item.valid for item in samples):
            errors.append(f"{label} must contain two valid FilesystemInspection records")
        elif samples[0] != first_inspection:
            errors.append(f"{label}[0] must equal the corresponding primary inspection")

    # Import locally to avoid a module cycle: EngineMountBinding uses
    # EnginePeerIdentity from this schema module.
    if (
        isinstance(envelope.mount, BindMountEvidence)
        and isinstance(envelope.engine_peer, EnginePeerIdentity)
        and _normalized_absolute_path(envelope.mount.source)
        and _normalized_absolute_path(envelope.mount.destination)
        and _normalized_absolute_path(envelope.host_include_path)
        and _normalized_absolute_path(envelope.runtime_include_path)
        and isinstance(envelope.engine_id, str)
        and isinstance(envelope.container_id, str)
    ):
        try:
            from nginx_linux_engine_mount_binding import (
                EngineMountBinding, EngineMountBindingResult,
            )
            from nginx_mount_mapping import BindMountMapping
            from nginx_repeated_identity_gate import compare_repeated_host_container_samples

            mapping = BindMountMapping(
                host_path=envelope.host_include_path,
                runtime_path=envelope.runtime_include_path,
                mount_source=envelope.mount.source,
                mount_destination=envelope.mount.destination,
                relative_path=posixpath.relpath(
                    envelope.host_include_path, envelope.mount.source
                ),
                read_write=envelope.mount.read_write,
            )
            binding = EngineMountBinding(
                engine_id=envelope.engine_id,
                container_id=envelope.container_id,
                engine_peer=envelope.engine_peer,
                mapping=mapping,
            )
            identity_gate = compare_repeated_host_container_samples(
                binding_result=EngineMountBindingResult(True, binding, ()),
                host_samples=envelope.host_filesystem_samples,
                container_samples=envelope.container_filesystem_samples,
            )
            if identity_gate.status != "MATCHED":
                errors.extend(
                    f"repeated identity evidence: {item}"
                    for item in identity_gate.diagnostics
                )
                if not identity_gate.diagnostics:
                    errors.append(
                        f"repeated identity evidence returned {identity_gate.status}"
                    )
        except Exception as exc:
            errors.append(
                f"repeated identity evidence could not be validated ({type(exc).__name__})"
            )

    for label, samples in (("host_mount_namespace_samples", envelope.host_mount_namespace_samples), ("container_mount_namespace_samples", envelope.container_mount_namespace_samples)):
        if not isinstance(samples, tuple) or len(samples) != 2:
            errors.append(f"{label} must contain exactly two immutable samples")
            continue
        if any(not isinstance(item, MountNamespaceIdentity) or not _nonnegative_int(item.device) or not _positive_int(item.inode) for item in samples):
            errors.append(f"{label} must contain two valid namespace identities")
            continue
        if samples[0] != samples[1]:
            errors.append(f"{label} changed between observations")

    # Protocol v7 brackets every path-inspection sample with mountinfo.
    # The existing *_mountinfo_samples arrays are the after snapshots;
    # *_mountinfo_before_samples carry the corresponding before snapshots.
    for label, before_samples, after_samples in (
        ("host_mountinfo", envelope.host_mountinfo_before_samples, envelope.host_mountinfo_samples),
        ("container_mountinfo", envelope.container_mountinfo_before_samples, envelope.container_mountinfo_samples),
    ):
        if not isinstance(before_samples, tuple) or len(before_samples) != 2:
            errors.append(f"{label}_before_samples must contain exactly two immutable snapshots")
            continue
        if not isinstance(after_samples, tuple) or len(after_samples) != 2:
            errors.append(f"{label}_after_samples must contain exactly two immutable snapshots")
            continue
        for index, (before, after) in enumerate(zip(before_samples, after_samples)):
            if not isinstance(before, MountInfoSnapshotEvidence) or not isinstance(after, MountInfoSnapshotEvidence):
                errors.append(f"{label} sample {index + 1} must contain valid before/after snapshots")
                continue
            if before.namespace_identity != after.namespace_identity:
                errors.append(f"{label} sample {index + 1} namespace identity changed around filesystem inspection")
            if before.mountinfo_text != after.mountinfo_text:
                errors.append(f"{label} sample {index + 1} mount table changed around filesystem inspection")

    for label, snapshots, namespace_samples, profiles, expected_path in (
        ("host_mountinfo_samples", envelope.host_mountinfo_samples, envelope.host_mount_namespace_samples, envelope.host_filesystem_profiles, envelope.host_include_path),
        ("container_mountinfo_samples", envelope.container_mountinfo_samples, envelope.container_mount_namespace_samples, envelope.container_filesystem_profiles, envelope.runtime_include_path),
    ):
        if not isinstance(snapshots, tuple) or len(snapshots) != 2:
            errors.append(f"{label} must contain exactly two immutable snapshots")
            continue
        if not isinstance(namespace_samples, tuple) or len(namespace_samples) != 2 or not isinstance(profiles, tuple) or len(profiles) != 2:
            errors.append(f"{label} namespace binding and profiles must each contain exactly two records")
            continue
        for index, snapshot in enumerate(snapshots):
            if not isinstance(snapshot, MountInfoSnapshotEvidence):
                errors.append(f"{label}[{index}] must be MountInfoSnapshotEvidence")
                continue
            identity = snapshot.namespace_identity
            if not isinstance(identity, MountNamespaceIdentity) or not _nonnegative_int(identity.device) or not _positive_int(identity.inode):
                errors.append(f"{label}[{index}] has an invalid namespace identity")
                continue
            if identity != namespace_samples[index]:
                errors.append(f"{label}[{index}] namespace identity does not match its namespace sample")
            if not isinstance(snapshot.mountinfo_text, str) or not snapshot.mountinfo_text.strip() or len(snapshot.mountinfo_text.encode("utf-8", errors="ignore")) > 256 * 1024 or "\x00" in snapshot.mountinfo_text:
                errors.append(f"{label}[{index}] mountinfo text is empty, invalid, or oversized")
                continue
            recomputed = inspect_filesystem_profile(expected_path, snapshot.mountinfo_text)
            if recomputed != profiles[index]:
                errors.append(f"{label}[{index}] mountinfo content does not reproduce its filesystem profile")

    for label, samples, mount_samples, expected_length, repeats in (
        ("host_filesystem_namespace_samples", envelope.host_filesystem_namespace_samples, envelope.host_mount_namespace_samples, 2, 1),
        ("container_filesystem_namespace_samples", envelope.container_filesystem_namespace_samples, envelope.container_mount_namespace_samples, 4, 2),
    ):
        if not isinstance(samples, tuple) or len(samples) != expected_length:
            errors.append(f"{label} must contain exactly {expected_length} namespace-bound filesystem samples")
            continue
        if not isinstance(mount_samples, tuple) or len(mount_samples) != 2:
            errors.append(f"{label} cannot bind to malformed mount namespace samples")
            continue
        for index, identity in enumerate(samples):
            if not isinstance(identity, MountNamespaceIdentity) or not _nonnegative_int(identity.device) or not _positive_int(identity.inode):
                errors.append(f"{label}[{index}] has an invalid namespace identity")
                continue
            mount_index = index if repeats == 1 else index // repeats
            if identity != mount_samples[mount_index]:
                errors.append(f"{label}[{index}] does not match its associated mountinfo namespace")

    # Protocol v8 binds every path component to the kernel-reported mount ID
    # of the descriptor used for that exact filesystem observation.
    for label, id_samples, inspections, snapshots, repeats in (
        ("host_mount_id_samples", envelope.host_mount_id_samples, envelope.host_filesystem_samples, envelope.host_mountinfo_samples, 1),
        ("container_mount_id_samples", envelope.container_mount_id_samples, envelope.container_filesystem_samples, envelope.container_mountinfo_samples, 2),
    ):
        expected_count = 2 if repeats == 1 else 4
        if not isinstance(id_samples, tuple) or len(id_samples) != expected_count:
            errors.append(f"{label} must contain exactly {expected_count} component-aligned mount ID samples")
            continue
        if not isinstance(inspections, tuple) or len(inspections) != 2 or not isinstance(snapshots, tuple) or len(snapshots) != 2:
            errors.append(f"{label} cannot bind to malformed filesystem inspections or mountinfo snapshots")
            continue
        for sample_index, mount_ids in enumerate(id_samples):
            inspection_index = sample_index if repeats == 1 else sample_index // repeats
            inspection = inspections[inspection_index]
            snapshot = snapshots[inspection_index]
            if not isinstance(mount_ids, tuple) or not isinstance(inspection, FilesystemInspection) or not isinstance(snapshot, MountInfoSnapshotEvidence):
                errors.append(f"{label}[{sample_index}] has invalid evidence types")
                continue
            if len(mount_ids) != len(inspection.components):
                errors.append(f"{label}[{sample_index}] must have one mount ID per path component")
                continue
            try:
                records = parse_mountinfo(snapshot.mountinfo_text)
            except (TypeError, ValueError):
                errors.append(f"{label}[{sample_index}] cannot parse its associated mountinfo")
                continue
            for component_index, (component, mount_id) in enumerate(zip(inspection.components, mount_ids)):
                if not _positive_int(mount_id):
                    errors.append(f"{label}[{sample_index}][{component_index}] must be a positive integer")
                    continue
                try:
                    expected_mount = resolve_mount(component.path, records)
                except (TypeError, ValueError):
                    errors.append(f"{label}[{sample_index}][{component_index}] has no unambiguous mountinfo binding")
                    continue
                if mount_id != expected_mount.mount_id:
                    errors.append(f"{label}[{sample_index}][{component_index}] mount ID does not match mountinfo for {component.path!r}")

    profile_gate = compare_repeated_filesystem_profiles(
        host_profiles=envelope.host_filesystem_profiles,
        container_profiles=envelope.container_filesystem_profiles,
        expected_host_path=envelope.host_include_path,
        expected_container_path=envelope.runtime_include_path,
    )
    if profile_gate.status != "SUPPORTED":
        errors.extend(
            f"filesystem profile evidence: {item}"
            for item in profile_gate.diagnostics
        )
        if not profile_gate.diagnostics:
            errors.append(
                f"filesystem profile evidence returned {profile_gate.status}"
            )

    if not _positive_int(envelope.collection_started_monotonic_ns):
        errors.append("collection_started_monotonic_ns must be a positive integer")
    if not _positive_int(envelope.collection_finished_monotonic_ns):
        errors.append("collection_finished_monotonic_ns must be a positive integer")
    if (
        _positive_int(envelope.collection_started_monotonic_ns)
        and _positive_int(envelope.collection_finished_monotonic_ns)
        and envelope.collection_finished_monotonic_ns < envelope.collection_started_monotonic_ns
    ):
        errors.append("collection_finished_monotonic_ns precedes collection start")

    return HostEvidenceValidation(not errors, tuple(errors))
