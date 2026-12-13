#!/usr/bin/env python3
"""Read-only Linux collector for NGINX managed-path lstat evidence.

Traversal is component-wise and descriptor-relative. Parent directories are
opened with O_DIRECTORY|O_NOFOLLOW; the leaf is inspected with
follow_symlinks=False. No file contents are read and nothing is modified.
"""
from __future__ import annotations

import os
import posixpath
import stat
from dataclasses import dataclass
from typing import Any

from nginx_filesystem_inspector import FilesystemInspection, inspect_path_evidence


@dataclass(frozen=True)
class FilesystemCollectionResult:
    valid: bool
    inspection: FilesystemInspection | None
    diagnostics: tuple[str, ...]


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


def collect_path_evidence(
    path: object,
    *,
    expected_uid: int | None = None,
    expected_gid: int | None = None,
    reject_group_world_writable: bool = True,
    os_api: Any = os,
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

    required_flags = ("O_RDONLY", "O_DIRECTORY", "O_NOFOLLOW")
    if any(not hasattr(os_api, name) for name in required_flags):
        return FilesystemCollectionResult(
            False, None, ("platform lacks required O_DIRECTORY/O_NOFOLLOW flags",)
        )
    supported_dir_fd = getattr(os_api, "supports_dir_fd", None)
    if (
        not supported_dir_fd
        or os_api.open not in supported_dir_fd
        or os_api.stat not in supported_dir_fd
    ):
        return FilesystemCollectionResult(
            False, None,
            ("platform lacks descriptor-relative open/stat support",)
        )

    flags = os_api.O_RDONLY | os_api.O_DIRECTORY | os_api.O_NOFOLLOW
    descriptors: list[int] = []
    observations: list[dict[str, Any]] = []
    try:
        root_fd = os_api.open("/", flags)
        descriptors.append(root_fd)
        observations.append(_observation("/", os_api.fstat(root_fd)))

        parts = path.strip("/").split("/")
        current_fd = root_fd
        current_path = ""
        for part in parts[:-1]:
            current_path += "/" + part
            child_fd = os_api.open(part, flags, dir_fd=current_fd)
            descriptors.append(child_fd)
            observations.append(_observation(current_path, os_api.fstat(child_fd)))
            current_fd = child_fd

        leaf_name = parts[-1]
        leaf_path = current_path + "/" + leaf_name
        leaf_metadata = os_api.stat(
            leaf_name, dir_fd=current_fd, follow_symlinks=False
        )
        observations.append(_observation(leaf_path, leaf_metadata))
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
        inspection.valid, inspection, inspection.diagnostics
    )
