#!/usr/bin/env python3
"""Pure validation of caller-supplied lstat evidence for a managed NGINX path.

No filesystem access or mutation occurs here. A collector must obtain each
component with lstat semantics (never stat-following symlinks) and supply the
complete root-to-leaf chain. This module validates evidence shape and policy.
"""
from __future__ import annotations

import posixpath
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PathComponent:
    path: str
    kind: str
    mode: int
    uid: int
    gid: int
    device: int
    inode: int
    is_symlink: bool


@dataclass(frozen=True)
class FilesystemInspection:
    valid: bool
    path: str
    components: tuple[PathComponent, ...]
    diagnostics: tuple[str, ...]


def _expected_chain(path: str) -> tuple[str, ...]:
    parts = path.strip("/").split("/")
    return ("/",) + tuple("/" + "/".join(parts[:index]) for index in range(1, len(parts) + 1))


def inspect_path_evidence(
    path: object,
    observations: Any,
    *,
    expected_uid: int | None = None,
    expected_gid: int | None = None,
    reject_group_world_writable: bool = True,
) -> FilesystemInspection:
    """Validate a complete lstat observation chain for one absolute path.

    Each observation has: path, kind ('directory'|'regular'|'other'),
    mode (permission/special bits only, 0..0o7777), uid, gid, device,
    inode, and is_symlink. Root and every parent must be directories;
    the leaf must be a regular non-symlink file. Group/world-writable
    components are rejected by default. Optional UID/GID expectations
    apply to the leaf only; no ownership policy is invented here.
    """
    errors: list[str] = []
    if not isinstance(path, str) or not path.startswith("/") or path == "/" or posixpath.normpath(path) != path or "\\" in path or any(p in (".", "..") for p in path.split("/")):
        return FilesystemInspection(False, str(path), (), ("path must be a normalized absolute non-root POSIX path",))
    if expected_uid is not None and (isinstance(expected_uid, bool) or not isinstance(expected_uid, int) or expected_uid < 0):
        errors.append("expected_uid must be a non-negative integer or None")
    if expected_gid is not None and (isinstance(expected_gid, bool) or not isinstance(expected_gid, int) or expected_gid < 0):
        errors.append("expected_gid must be a non-negative integer or None")
    if not isinstance(reject_group_world_writable, bool):
        errors.append("reject_group_world_writable must be a boolean")
    if not isinstance(observations, (list, tuple)):
        return FilesystemInspection(False, path, (), tuple(errors + ["observations must be a list or tuple"]))

    expected = _expected_chain(path)
    if len(observations) != len(expected):
        errors.append(f"observation chain must contain exactly {len(expected)} components from root through target")
    parsed: list[PathComponent] = []
    for index, raw in enumerate(observations):
        if not isinstance(raw, dict):
            errors.append(f"component[{index}] must be an object")
            continue
        required = ("path", "kind", "mode", "uid", "gid", "device", "inode", "is_symlink")
        missing = [key for key in required if key not in raw]
        if missing:
            errors.append(f"component[{index}] is missing fields: {', '.join(missing)}")
            continue
        values = {key: raw[key] for key in required}
        if not isinstance(values["path"], str):
            errors.append(f"component[{index}].path must be a string")
            continue
        if index < len(expected) and values["path"] != expected[index]:
            errors.append(f"component[{index}] path must be {expected[index]!r}, got {values['path']!r}")
        if values["kind"] not in ("directory", "regular", "other"):
            errors.append(f"component[{index}].kind must be directory, regular, or other")
            continue
        numeric_ok = True
        for key in ("mode", "uid", "gid", "device", "inode"):
            value = values[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                errors.append(f"component[{index}].{key} must be a non-negative integer")
                numeric_ok = False
        if numeric_ok and values["mode"] > 0o7777:
            errors.append(f"component[{index}].mode must contain permission/special bits only (0..0o7777)")
            numeric_ok = False
        if not isinstance(values["is_symlink"], bool):
            errors.append(f"component[{index}].is_symlink must be a boolean")
            continue
        if not numeric_ok:
            continue
        component = PathComponent(**values)
        parsed.append(component)
        if component.is_symlink:
            errors.append(f"component {component.path!r} is a symlink; refusing path traversal")
        if index < len(expected) - 1 and component.kind != "directory":
            errors.append(f"parent component {component.path!r} is not a directory")
        if index == len(expected) - 1 and component.kind != "regular":
            errors.append(f"target {component.path!r} is not a regular file")
        if reject_group_world_writable and component.mode & 0o022:
            errors.append(f"component {component.path!r} is group- or world-writable")
    if parsed and len(parsed) == len(expected):
        leaf = parsed[-1]
        if expected_uid is not None and leaf.uid != expected_uid:
            errors.append(f"target owner UID {leaf.uid} does not match expected UID {expected_uid}")
        if expected_gid is not None and leaf.gid != expected_gid:
            errors.append(f"target owner GID {leaf.gid} does not match expected GID {expected_gid}")
    return FilesystemInspection(not errors, path, tuple(parsed), tuple(errors))
