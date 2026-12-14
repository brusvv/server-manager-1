#!/usr/bin/env python3
"""Read-only parsing and conservative classification of Linux mountinfo.

This module consumes caller-supplied /proc/self/mountinfo text. It performs
no I/O. It does not infer that equal filesystem names alone prove identity:
the host and container records must resolve to the same filesystem type and
major:minor device, and only the explicitly reviewed local filesystem profile
is eligible for a later identity comparison.
"""
from __future__ import annotations

import posixpath
from dataclasses import dataclass

SUPPORTED = "SUPPORTED"
UNSUPPORTED = "UNSUPPORTED"
INDETERMINATE = "INDETERMINATE"

# Initial allowlist is intentionally narrow. This is a prerequisite profile,
# not a claim that every mount option or filesystem implementation is safe.
_LOCAL_FILESYSTEM_ALLOWLIST = frozenset({"ext4", "xfs"})
_KNOWN_UNSUPPORTED = frozenset({
    "9p", "cifs", "fuse", "fuseblk", "nfs", "nfs4", "smb3",
    "tmpfs", "vfat", "zfs",
})


@dataclass(frozen=True)
class MountInfo:
    mount_id: int
    parent_id: int
    major_minor: str
    root: str
    mountpoint: str
    mount_options: tuple[str, ...]
    optional_fields: tuple[str, ...]
    filesystem_type: str
    mount_source: str
    super_options: tuple[str, ...]


@dataclass(frozen=True)
class FilesystemProfile:
    status: str
    path: str
    mount_id: int | None
    major_minor: str | None
    filesystem_type: str | None
    mountpoint: str | None
    diagnostics: tuple[str, ...]


def _unescape_mount_field(value: str) -> str:
    """Decode the four octal escapes defined by proc_pid_mountinfo(5)."""
    replacements = {"040": " ", "011": "\t", "012": "\n", "134": "\\"}
    output: list[str] = []
    index = 0
    while index < len(value):
        if value[index] == "\\" and index + 3 < len(value):
            code = value[index + 1:index + 4]
            if code in replacements:
                output.append(replacements[code])
                index += 4
                continue
        output.append(value[index])
        index += 1
    return "".join(output)


def parse_mountinfo(text: object) -> tuple[MountInfo, ...]:
    """Parse Linux mountinfo text, rejecting malformed or ambiguous records."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("mountinfo must be a non-empty string")
    records: list[MountInfo] = []
    seen_ids: set[int] = set()
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        fields = line.split()
        try:
            separator = fields.index("-")
        except ValueError as exc:
            raise ValueError(f"mountinfo line {line_number} has no field separator") from exc
        if separator < 6 or len(fields) < separator + 4:
            raise ValueError(f"mountinfo line {line_number} has an incomplete record")
        try:
            mount_id = int(fields[0])
            parent_id = int(fields[1])
        except ValueError as exc:
            raise ValueError(f"mountinfo line {line_number} has invalid mount IDs") from exc
        if mount_id <= 0 or parent_id < 0 or mount_id in seen_ids:
            raise ValueError(f"mountinfo line {line_number} has invalid or duplicate mount ID")
        major_minor = fields[2]
        if not __import__("re").fullmatch(r"[0-9]+:[0-9]+", major_minor):
            raise ValueError(f"mountinfo line {line_number} has invalid major:minor")
        root = _unescape_mount_field(fields[3])
        mountpoint = _unescape_mount_field(fields[4])
        if not root.startswith("/") or not mountpoint.startswith("/"):
            raise ValueError(f"mountinfo line {line_number} has non-absolute root or mountpoint")
        if posixpath.normpath(root) != root or posixpath.normpath(mountpoint) != mountpoint:
            raise ValueError(f"mountinfo line {line_number} has non-normalized paths")
        filesystem_type = fields[separator + 1]
        mount_source = _unescape_mount_field(fields[separator + 2])
        if not filesystem_type:
            raise ValueError(f"mountinfo line {line_number} has empty filesystem type")
        records.append(MountInfo(
            mount_id=mount_id,
            parent_id=parent_id,
            major_minor=major_minor,
            root=root,
            mountpoint=mountpoint,
            mount_options=tuple(fields[5].split(",")),
            optional_fields=tuple(fields[6:separator]),
            filesystem_type=filesystem_type,
            mount_source=mount_source,
            super_options=tuple(fields[separator + 3].split(",")),
        ))
        seen_ids.add(mount_id)
    if not records:
        raise ValueError("mountinfo contains no mount records")
    return tuple(records)


def resolve_mount(path: object, records: object) -> MountInfo:
    """Return the most-specific mountpoint covering a normalized absolute path."""
    if (
        not isinstance(path, str) or not path.startswith("/")
        or posixpath.normpath(path) != path or "\\" in path
        or any(part in (".", "..") for part in path.split("/"))
    ):
        raise ValueError("path must be a normalized absolute POSIX path")
    if not isinstance(records, (tuple, list)) or not records:
        raise ValueError("records must be a non-empty sequence of MountInfo")
    if any(not isinstance(record, MountInfo) for record in records):
        raise ValueError("records must contain only MountInfo")
    candidates = [
        record for record in records
        if path == record.mountpoint
        or record.mountpoint == "/"
        or path.startswith(record.mountpoint.rstrip("/") + "/")
    ]
    if not candidates:
        raise ValueError("no mountinfo record covers the requested path")
    longest = max(len(record.mountpoint) for record in candidates)
    matches = [record for record in candidates if len(record.mountpoint) == longest]
    if len(matches) != 1:
        raise ValueError("mountinfo has ambiguous equally-specific mountpoints")
    return matches[0]


def inspect_filesystem_profile(path: object, mountinfo_text: object) -> FilesystemProfile:
    """Resolve and classify the filesystem backing one path from mountinfo."""
    try:
        record = resolve_mount(path, parse_mountinfo(mountinfo_text))
    except (TypeError, ValueError) as exc:
        return FilesystemProfile(
            INDETERMINATE, str(path), None, None, None, None,
            (f"filesystem profile could not be resolved: {exc}",),
        )
    fstype = record.filesystem_type.lower()
    if fstype == "overlay":
        return FilesystemProfile(
            INDETERMINATE, path, record.mount_id, record.major_minor,
            record.filesystem_type, record.mountpoint,
            ("OverlayFS identity semantics depend on configuration such as xino; profile is not inferred from mountinfo alone",),
        )
    if any("idmapped" in field.lower() for field in record.optional_fields):
        return FilesystemProfile(
            INDETERMINATE, path, record.mount_id, record.major_minor,
            record.filesystem_type, record.mountpoint,
            ("idmapped mount detected; filesystem identity profile requires separate review",),
        )
    if fstype in _KNOWN_UNSUPPORTED:
        return FilesystemProfile(
            UNSUPPORTED, path, record.mount_id, record.major_minor,
            record.filesystem_type, record.mountpoint,
            (f"filesystem type {record.filesystem_type!r} is outside the reviewed local-filesystem profile",),
        )
    if fstype not in _LOCAL_FILESYSTEM_ALLOWLIST:
        return FilesystemProfile(
            INDETERMINATE, path, record.mount_id, record.major_minor,
            record.filesystem_type, record.mountpoint,
            (f"filesystem type {record.filesystem_type!r} is not in the reviewed allowlist",),
        )
    return FilesystemProfile(
        SUPPORTED, path, record.mount_id, record.major_minor,
        record.filesystem_type, record.mountpoint, (),
    )


def compare_filesystem_profiles(
    host_profile: object, container_profile: object
) -> FilesystemProfile:
    """Require a compatible reviewed profile on both sides before inode comparison."""
    if not isinstance(host_profile, FilesystemProfile) or not isinstance(container_profile, FilesystemProfile):
        return FilesystemProfile(
            INDETERMINATE, "", None, None, None, None,
            ("host and container profiles must be FilesystemProfile records",),
        )
    if host_profile.status != SUPPORTED or container_profile.status != SUPPORTED:
        return FilesystemProfile(
            INDETERMINATE, "", None, None, None, None,
            ("both host and container filesystem profiles must be SUPPORTED",
             *(f"host: {item}" for item in host_profile.diagnostics),
             *(f"container: {item}" for item in container_profile.diagnostics)),
        )
    if (
        host_profile.filesystem_type != container_profile.filesystem_type
        or host_profile.major_minor != container_profile.major_minor
    ):
        return FilesystemProfile(
            INDETERMINATE, "", None, None, None, None,
            ("host and container filesystem type or major:minor device differs",),
        )
    return FilesystemProfile(
        SUPPORTED, "", host_profile.mount_id, host_profile.major_minor,
        host_profile.filesystem_type, host_profile.mountpoint, (),
    )
