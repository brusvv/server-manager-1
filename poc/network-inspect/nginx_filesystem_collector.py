#!/usr/bin/env python3
"""Read-only Linux collector for NGINX managed-path lstat evidence.

Traversal is component-wise and descriptor-relative. Parent directories are
opened with O_DIRECTORY|O_NOFOLLOW; the leaf is inspected through an O_PATH|
O_NOFOLLOW descriptor. Kernel mount IDs are read from each descriptor's fdinfo.
No file contents are read and nothing is modified.
"""
from __future__ import annotations

import os
import posixpath
import stat
from dataclasses import dataclass
from typing import Any

from nginx_filesystem_inspector import FilesystemInspection, inspect_path_evidence
from nginx_statx_mount_id import get_unique_mount_id


@dataclass(frozen=True)
class FilesystemCollectionResult:
    valid: bool
    inspection: FilesystemInspection | None
    diagnostics: tuple[str, ...]
    mount_ids: tuple[int, ...] = ()
    unique_mount_ids: tuple[int, ...] = ()


def _kind(mode: int) -> str:
    if stat.S_ISDIR(mode):
        return "directory"
    if stat.S_ISREG(mode):
        return "regular"
    return "other"


def _observation(path: str, metadata: Any) -> dict[str, Any]:
    return {
        "path": path,
        "kind": _kind(metadata.st_mode),
        "mode": stat.S_IMODE(metadata.st_mode),
        "uid": metadata.st_uid,
        "gid": metadata.st_gid,
        "device": metadata.st_dev,
        "inode": metadata.st_ino,
        "is_symlink": stat.S_ISLNK(metadata.st_mode),
    }


def _mount_id_for_fd(descriptor: int, *, os_api: Any) -> int:
    path = f"/proc/self/fdinfo/{descriptor}"
    fd = os_api.open(path, os_api.O_RDONLY | os_api.O_CLOEXEC | os_api.O_NOFOLLOW)
    try:
        payload = os_api.read(fd, 8193)
    finally:
        os_api.close(fd)
    if not isinstance(payload, bytes) or len(payload) > 8192:
        raise OSError("fdinfo mount ID record is missing or oversized")
    try:
        lines = payload.decode("ascii").splitlines()
    except UnicodeDecodeError as exc:
        raise OSError("fdinfo is not ASCII") from exc
    matches = [line.split()[1] for line in lines if line.startswith("mnt_id:") and len(line.split()) == 2]
    if len(matches) != 1 or not matches[0].isdigit() or int(matches[0]) <= 0:
        raise OSError("fdinfo did not provide exactly one positive mount ID")
    return int(matches[0])

def collect_path_evidence(
    path: object,
    *,
    expected_uid: int | None = None,
    expected_gid: int | None = None,
    reject_group_world_writable: bool = True,
    os_api: Any = os,
    unique_mount_id_probe: Any = get_unique_mount_id,
) -> FilesystemCollectionResult:
    """Collect and validate a path's metadata without following symlinks.

    Linux/POSIX dir_fd support and O_NOFOLLOW/O_DIRECTORY are required.
    The path must be a normalized absolute non-root POSIX path. Every parent
    is opened relative to the already-open parent descriptor, preventing a
    symlink component from being traversed between path parsing and lookup.
    """
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or path == "/"
        or posixpath.normpath(path) != path
        or "\\" in path
        or any(part in (".", "..") for part in path.split("/"))
    ):
        return FilesystemCollectionResult(
            False, None, ("path must be a normalized absolute non-root POSIX path",)
        )

    required_flags = ("O_RDONLY", "O_DIRECTORY", "O_NOFOLLOW", "O_CLOEXEC", "O_PATH")
    if any(not hasattr(os_api, name) for name in required_flags):
        return FilesystemCollectionResult(
            False, None, ("platform lacks required O_DIRECTORY/O_NOFOLLOW flags",)
        )
    supported_dir_fd = getattr(os_api, "supports_dir_fd", None)
    if (
        not supported_dir_fd
        or os_api.open not in supported_dir_fd
    ):
        return FilesystemCollectionResult(
            False, None,
            ("platform lacks descriptor-relative open/stat support",)
        )

    flags = os_api.O_RDONLY | os_api.O_DIRECTORY | os_api.O_NOFOLLOW | os_api.O_CLOEXEC
    descriptors: list[int] = []
    observations: list[dict[str, Any]] = []
    mount_ids: list[int] = []
    unique_mount_ids: list[int] = []
    try:
        root_fd = os_api.open("/", flags)
        descriptors.append(root_fd)
        observations.append(_observation("/", os_api.fstat(root_fd)))
        mount_ids.append(_mount_id_for_fd(root_fd, os_api=os_api))
        unique_mount_ids.append(unique_mount_id_probe(root_fd))

        parts = path.strip("/").split("/")
        current_fd = root_fd
        current_path = ""
        for part in parts[:-1]:
            current_path += "/" + part
            child_fd = os_api.open(part, flags, dir_fd=current_fd)
            descriptors.append(child_fd)
            observations.append(_observation(current_path, os_api.fstat(child_fd)))
            mount_ids.append(_mount_id_for_fd(child_fd, os_api=os_api))
            unique_mount_ids.append(unique_mount_id_probe(child_fd))
            current_fd = child_fd

        leaf_name = parts[-1]
        leaf_path = current_path + "/" + leaf_name
        leaf_fd = os_api.open(leaf_name, os_api.O_PATH | os_api.O_NOFOLLOW | os_api.O_CLOEXEC, dir_fd=current_fd)
        descriptors.append(leaf_fd)
        leaf_metadata = os_api.fstat(leaf_fd)
        observations.append(_observation(leaf_path, leaf_metadata))
        mount_ids.append(_mount_id_for_fd(leaf_fd, os_api=os_api))
        unique_mount_ids.append(unique_mount_id_probe(leaf_fd))
    except (OSError, TypeError, NotImplementedError) as exc:
        return FilesystemCollectionResult(
            False, None,
            (f"filesystem evidence collection failed closed ({type(exc).__name__}): {exc}",),
        )
    finally:
        for descriptor in reversed(descriptors):
            try:
                os_api.close(descriptor)
            except OSError:
                pass

    inspection = inspect_path_evidence(
        path,
        observations,
        expected_uid=expected_uid,
        expected_gid=expected_gid,
        reject_group_world_writable=reject_group_world_writable,
    )
    return FilesystemCollectionResult(
        inspection.valid, inspection, inspection.diagnostics, tuple(mount_ids), tuple(unique_mount_ids)
    )
