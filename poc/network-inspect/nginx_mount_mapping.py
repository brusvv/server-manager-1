#!/usr/bin/env python3
"""Pure validation of an explicit host-path to container-path bind mount.

The caller supplies Docker inspect mount data and both expected paths.
This module does not invoke Docker, inspect the host filesystem, resolve
symlinks, or infer a deployment layout.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class BindMountMapping:
    host_path: str
    runtime_path: str
    mount_source: str
    mount_destination: str
    relative_path: str
    read_write: bool


@dataclass(frozen=True)
class MountMappingResult:
    valid: bool
    mapping: BindMountMapping | None
    diagnostics: tuple[str, ...]


def _canonical_absolute_path(value: Any, label: str) -> tuple[str | None, str | None]:
    if not isinstance(value, str) or not value.startswith("/"):
        return None, f"{label} must be an absolute POSIX path"
    if value == "/" or posixpath.normpath(value) != value:
        return None, f"{label} must be a normalized non-root path without dot segments"
    if "\\" in value or any(part in (".", "..") for part in value.split("/")):
        return None, f"{label} contains an unsupported path component"
    return value, None


def resolve_bind_mount_mapping(
    host_path: str,
    runtime_path: str,
    mounts: Any,
) -> MountMappingResult:
    """Prove that exactly one supplied Docker bind mount maps these paths.

    Matching is by exact relative suffix beneath a bind mount's Source and
    Destination. Overlapping mounts are treated as ambiguous rather than
    relying on Docker's mount precedence. Mounts are expected in the shape
    returned by Docker inspect: Type, Source, Destination, RW.
    """
    host, host_error = _canonical_absolute_path(host_path, "host_path")
    runtime, runtime_error = _canonical_absolute_path(runtime_path, "runtime_path")
    errors = [item for item in (host_error, runtime_error) if item]
    if errors:
        return MountMappingResult(False, None, tuple(errors))
    if not isinstance(mounts, (list, tuple)):
        return MountMappingResult(False, None, ("mounts must be a list or tuple",))

    matches: list[BindMountMapping] = []
    malformed: list[str] = []
    for index, item in enumerate(mounts):
        if not isinstance(item, dict):
            malformed.append(f"mount[{index}] is not an object")
            continue
        if item.get("Type") != "bind":
            continue
        source, source_error = _canonical_absolute_path(item.get("Source"), f"mount[{index}].Source")
        destination, destination_error = _canonical_absolute_path(
            item.get("Destination"), f"mount[{index}].Destination"
        )
        if source_error or destination_error:
            malformed.append(source_error or destination_error or f"mount[{index}] has invalid paths")
            continue

        try:
            common = posixpath.commonpath((host, source))
        except ValueError:
            continue
        if common != source:
            continue
        relative = posixpath.relpath(host, source)
        mapped = destination if relative == "." else posixpath.join(destination, relative)
        if mapped != runtime:
            continue
        read_write = item.get("RW")
        if not isinstance(read_write, bool):
            malformed.append(f"mount[{index}].RW must be a boolean")
            continue
        matches.append(BindMountMapping(
            host_path=host,
            runtime_path=runtime,
            mount_source=source,
            mount_destination=destination,
            relative_path=relative,
            read_write=read_write,
        ))

    if malformed:
        return MountMappingResult(False, None, tuple(malformed))
    if not matches:
        return MountMappingResult(
            False, None,
            (f"no Docker bind mount maps host path {host!r} to runtime path {runtime!r}",),
        )
    if len(matches) != 1:
        return MountMappingResult(
            False, None,
            (f"{len(matches)} Docker bind mounts map the requested paths; refusing ambiguous mapping",),
        )
    return MountMappingResult(True, matches[0], ())
