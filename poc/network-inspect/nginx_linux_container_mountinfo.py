#!/usr/bin/env python3
"""Bind descriptor-observed mount IDs to one same-namespace Engine mountinfo snapshot.

The fdinfo mnt_id values used by PR #52 are meaningful only in the mount
namespace represented by the procfs reader. This module proves that the
collector, pinned container process, and same-session Engine exec share one
mount namespace before correlating those IDs. It never compares mount IDs
across namespaces.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from nginx_linux_engine_session import EngineExecResult

_MAX_MOUNTINFO_BYTES = 256 * 1024
_MOUNTINFO_ESCAPE = re.compile(r"\\([0-7]{3})")
_DECIMAL = re.compile(r"[1-9][0-9]*")
_MAJOR_MINOR = re.compile(r"(0|[1-9][0-9]*):(0|[1-9][0-9]*)")


class ContainerMountInfoError(ValueError):
    """Mountinfo cannot be bound to the verified container root."""


@dataclass(frozen=True)
class MountInfoEntry:
    mount_id: int
    parent_id: int
    major: int
    minor: int
    root: str
    mount_point: str
    mount_options: tuple[str, ...]
    optional_fields: tuple[str, ...]
    filesystem_type: str
    mount_source: str
    super_options: tuple[str, ...]


@dataclass(frozen=True)
class ParsedMountInfoSnapshot:
    namespace_identity: tuple[int, int]
    entries: tuple[MountInfoEntry, ...]


@dataclass(frozen=True)
class BoundMountObservation:
    path: str
    mount_id: int
    unique_mount_id: int
    mountinfo: MountInfoEntry


@dataclass(frozen=True)
class ContainerMountInfoBinding:
    container_id: str
    namespace_identity: tuple[int, int]
    observations: tuple[BoundMountObservation, ...]
    mount_boundaries: tuple[tuple[str, str, int, int], ...]


@dataclass(frozen=True)
class ContainerMountInfoBindingResult:
    valid: bool
    binding: ContainerMountInfoBinding | None
    diagnostics: tuple[str, ...]


def _identity(device: object, inode: object, label: str) -> tuple[int, int]:
    if (
        isinstance(device, bool) or not isinstance(device, int) or device < 0
        or isinstance(inode, bool) or not isinstance(inode, int) or inode <= 0
    ):
        raise ContainerMountInfoError(f"{label} namespace identity is malformed")
    return device, inode


def _decode_mount_field(value: str) -> str:
    output: list[str] = []
    cursor = 0
    matches = tuple(_MOUNTINFO_ESCAPE.finditer(value))
    for match in matches:
        output.append(value[cursor:match.start()])
        code = int(match.group(1), 8)
        if code not in (0o040, 0o011, 0o012, 0o134):
            raise ContainerMountInfoError("mountinfo contains an unsupported octal escape")
        output.append(chr(code))
        cursor = match.end()
    output.append(value[cursor:])
    remainder = _MOUNTINFO_ESCAPE.sub("", value)
    if "\\" in remainder:
        raise ContainerMountInfoError("mountinfo contains a malformed octal escape")
    decoded = "".join(output)
    if "\x00" in decoded or any(ord(char) < 32 and char not in "\t\n" for char in decoded):
        raise ContainerMountInfoError("mountinfo field contains a control character")
    return decoded


def _positive_decimal(value: str, label: str) -> int:
    if _DECIMAL.fullmatch(value) is None:
        raise ContainerMountInfoError(f"mountinfo {label} must be a positive decimal integer")
    return int(value)


def parse_mountinfo_text(text: object) -> tuple[MountInfoEntry, ...]:
    """Strictly parse Linux mountinfo records; preserve unknown optional fields."""
    if not isinstance(text, str) or not text or len(text.encode("utf-8")) > _MAX_MOUNTINFO_BYTES:
        raise ContainerMountInfoError("mountinfo text is missing or exceeds the size limit")
    if "\x00" in text or not text.endswith("\n"):
        raise ContainerMountInfoError("mountinfo must be NUL-free and newline terminated")
    entries: list[MountInfoEntry] = []
    seen_ids: set[int] = set()
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line:
            raise ContainerMountInfoError(f"mountinfo line {line_number} is empty")
        fields = line.split()
        separators = [index for index, field in enumerate(fields) if field == "-"]
        if len(separators) != 1:
            raise ContainerMountInfoError(f"mountinfo line {line_number} has no unique separator")
        separator = separators[0]
        if separator < 6 or len(fields) - separator != 4:
            raise ContainerMountInfoError(f"mountinfo line {line_number} has an invalid field count")
        mount_id = _positive_decimal(fields[0], "mount ID")
        parent_id = _positive_decimal(fields[1], "parent ID")
        if mount_id in seen_ids:
            raise ContainerMountInfoError("mountinfo contains duplicate mount IDs")
        seen_ids.add(mount_id)
        device_match = _MAJOR_MINOR.fullmatch(fields[2])
        if device_match is None:
            raise ContainerMountInfoError(f"mountinfo line {line_number} has malformed major:minor")
        major, minor = int(device_match.group(1)), int(device_match.group(2))
        root = _decode_mount_field(fields[3])
        mount_point = _decode_mount_field(fields[4])
        if not root.startswith("/") or not mount_point.startswith("/"):
            raise ContainerMountInfoError(f"mountinfo line {line_number} paths must be absolute")
        mount_options = tuple(fields[5].split(","))
        if not mount_options or any(not item for item in mount_options):
            raise ContainerMountInfoError(f"mountinfo line {line_number} has malformed mount options")
        optional = tuple(fields[6:separator])
        if any(not item or item.startswith("-") for item in optional):
            raise ContainerMountInfoError(f"mountinfo line {line_number} has malformed optional fields")
        filesystem_type = fields[separator + 1]
        mount_source = _decode_mount_field(fields[separator + 2])
        super_options = tuple(fields[separator + 3].split(","))
        if not filesystem_type or not super_options or any(not item for item in super_options):
            raise ContainerMountInfoError(f"mountinfo line {line_number} has malformed filesystem fields")
        entries.append(MountInfoEntry(
            mount_id, parent_id, major, minor, root, mount_point,
            mount_options, optional, filesystem_type, mount_source, super_options,
        ))
    if not entries:
        raise ContainerMountInfoError("mountinfo contains no mount records")
    return tuple(entries)


def parse_engine_mountinfo_snapshot(stdout: object) -> ParsedMountInfoSnapshot:
    """Parse SMNS1 namespace framing around a same-session Engine mountinfo body."""
    if not isinstance(stdout, bytes) or len(stdout) > _MAX_MOUNTINFO_BYTES + 512:
        raise ContainerMountInfoError("Engine mountinfo snapshot is missing or oversized")
    try:
        text = stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ContainerMountInfoError("Engine mountinfo snapshot is not UTF-8") from exc
    lines = text.splitlines(keepends=True)
    if len(lines) < 3:
        raise ContainerMountInfoError("Engine mountinfo snapshot framing is incomplete")
    header = lines[0].rstrip("\n").split()
    footer = lines[-1].rstrip("\n").split()
    if (
        len(header) != 3 or header[0] != "SMNS1"
        or len(footer) != 3 or footer[0] != "SMNS1-END"
        or any(_DECIMAL.fullmatch(value) is None for value in header[1:] + footer[1:])
    ):
        raise ContainerMountInfoError("Engine mountinfo namespace framing is malformed")
    before = _identity(int(header[1]), int(header[2]), "Engine-before")
    after = _identity(int(footer[1]), int(footer[2]), "Engine-after")
    if before != after:
        raise ContainerMountInfoError("Engine mount namespace changed during mountinfo acquisition")
    body = "".join(lines[1:-1])
    # run_mountinfo_snapshot() emits one framing newline before its footer;
    # cat(1) already terminates the mountinfo body with its own newline.
    if body.endswith("\n\n"):
        body = body[:-1]
    if not body.endswith("\n") or not body:
        raise ContainerMountInfoError("Engine mountinfo body is empty or unterminated")
    return ParsedMountInfoSnapshot(before, parse_mountinfo_text(body))


def bind_container_mountinfo(
    *,
    container_root: object,
    collection: object,
    os_api: Any,
) -> ContainerMountInfoBindingResult:
    """Acquire and bind Engine mountinfo to PR #52's descriptor observations.

    The collector's procfs fdinfo mnt_id is accepted only if the collector's
    own mount namespace, the pinned target process namespace, and the namespace
    reported by the same-session Engine exec are exactly identical.
    """
    try:
        if getattr(container_root, "closed", True) is not False:
            raise ContainerMountInfoError("verified container root is closed")
        session = getattr(container_root, "session", None)
        process_root = getattr(container_root, "process_root", None)
        container_id = getattr(session, "container_id", None)
        proc_root = getattr(session, "proc_root", None)
        if not isinstance(container_id, str) or re.fullmatch(r"[0-9a-f]{64}", container_id) is None:
            raise ContainerMountInfoError("verified Engine session has no full container ID")
        if not isinstance(proc_root, str) or not proc_root.startswith("/"):
            raise ContainerMountInfoError("verified Engine session procfs root is invalid")
        expected_namespace = _identity(
            getattr(process_root, "mount_namespace_identity", None)[0],
            getattr(process_root, "mount_namespace_identity", None)[1],
            "pinned container",
        )
        if (
            getattr(session, "closed", True) is not False
            or getattr(collection, "valid", None) is not True
            or getattr(collection, "container_id", None) != container_id
            or getattr(collection, "inspection", None) is None
        ):
            raise ContainerMountInfoError("PR #52 collection or its same-session Engine root is invalid")
        inspection = collection.inspection
        if (
            getattr(inspection, "valid", None) is not True
            or getattr(collection, "path", None) != getattr(inspection, "path", None)
        ):
            raise ContainerMountInfoError("PR #52 path inspection is invalid or internally inconsistent")
        components = getattr(inspection, "components", None)
        mount_ids = getattr(collection, "mount_ids", None)
        unique_ids = getattr(collection, "unique_mount_ids", None)
        if (
            not isinstance(components, tuple) or not components
            or not isinstance(mount_ids, tuple) or len(mount_ids) != len(components)
            or not isinstance(unique_ids, tuple) or len(unique_ids) != len(components)
        ):
            raise ContainerMountInfoError("PR #52 component and mount-ID arrays are not aligned")
        for value in mount_ids + unique_ids:
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ContainerMountInfoError("PR #52 contains an invalid mount ID")

        collector_namespace_stat = os_api.stat(proc_root + "/self/ns/mnt")
        collector_namespace = _identity(
            collector_namespace_stat.st_dev, collector_namespace_stat.st_ino, "collector"
        )
        if collector_namespace != expected_namespace:
            raise ContainerMountInfoError(
                "collector fdinfo mount IDs are from a different mount namespace; refusing cross-namespace comparison"
            )

        snapshot_result = session.run_mountinfo_snapshot()
        if (
            not isinstance(snapshot_result, EngineExecResult)
            or snapshot_result.valid is not True
            or snapshot_result.exit_code != 0
            or snapshot_result.stderr
        ):
            raise ContainerMountInfoError("same-session Engine mountinfo snapshot did not complete cleanly")
        snapshot = parse_engine_mountinfo_snapshot(snapshot_result.stdout)
        if snapshot.namespace_identity != expected_namespace:
            raise ContainerMountInfoError("Engine mountinfo namespace differs from the pinned container process")
        collector_namespace_after_stat = os_api.stat(proc_root + "/self/ns/mnt")
        collector_namespace_after = _identity(
            collector_namespace_after_stat.st_dev,
            collector_namespace_after_stat.st_ino,
            "collector-after",
        )
        if collector_namespace_after != collector_namespace:
            raise ContainerMountInfoError("collector mount namespace changed during Engine mountinfo binding")

        by_id = {entry.mount_id: entry for entry in snapshot.entries}
        observations: list[BoundMountObservation] = []
        for component, mount_id, unique_id in zip(components, mount_ids, unique_ids):
            path = getattr(component, "path", None)
            if not isinstance(path, str) or not path.startswith("/"):
                raise ContainerMountInfoError("PR #52 component path is malformed")
            entry = by_id.get(mount_id)
            if entry is None:
                raise ContainerMountInfoError(
                    f"descriptor mount ID {mount_id} is absent from the same-namespace Engine mountinfo"
                )
            observations.append(BoundMountObservation(path, mount_id, unique_id, entry))

        boundaries = getattr(collection, "mount_boundaries", None)
        if not isinstance(boundaries, tuple):
            raise ContainerMountInfoError("PR #52 mount boundary collection is malformed")
        expected_boundaries: list[tuple[str, str, int, int]] = []
        for index in range(1, len(observations)):
            parent = observations[index - 1]
            child = observations[index]
            if (
                parent.mount_id != child.mount_id
                or parent.unique_mount_id != child.unique_mount_id
            ):
                expected_boundaries.append((parent.path, child.path, parent.mount_id, child.mount_id))
        boundary_records: list[tuple[str, str, int, int]] = []
        for boundary in boundaries:
            parent_id = getattr(boundary, "parent_mount_id", None)
            component_id = getattr(boundary, "component_mount_id", None)
            parent_path = getattr(boundary, "parent_path", None)
            component_path = getattr(boundary, "component_path", None)
            if parent_id not in by_id or component_id not in by_id:
                raise ContainerMountInfoError("mount boundary references an ID absent from Engine mountinfo")
            boundary_records.append((parent_path, component_path, parent_id, component_id))
        if tuple(boundary_records) != tuple(expected_boundaries):
            raise ContainerMountInfoError("PR #52 mount boundary records do not match adjacent descriptor observations")

        revalidation = container_root.revalidate()
        if getattr(revalidation, "valid", None) is not True:
            raise ContainerMountInfoError("verified container root changed during mountinfo binding")
        collector_namespace_final_stat = os_api.stat(proc_root + "/self/ns/mnt")
        collector_namespace_final = _identity(
            collector_namespace_final_stat.st_dev,
            collector_namespace_final_stat.st_ino,
            "collector-final",
        )
        if collector_namespace_final != expected_namespace:
            raise ContainerMountInfoError("collector mount namespace changed before binding completion")
        return ContainerMountInfoBindingResult(
            True,
            ContainerMountInfoBinding(
                container_id, expected_namespace, tuple(observations), tuple(boundary_records)
            ),
            (),
        )
    except Exception as exc:
        return ContainerMountInfoBindingResult(
            False, None,
            (f"container mountinfo binding failed closed ({type(exc).__name__}): {exc}",),
        )
