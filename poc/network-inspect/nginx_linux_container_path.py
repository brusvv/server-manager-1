#!/usr/bin/env python3
"""Read-only descriptor-relative traversal from a pinned container root.

The only accepted root is the pidfd-backed root FD owned by a
VerifiedContainerRoot. Each component is opened with openat2(2), relative to
the previously opened component FD. Resolution is constrained beneath that
FD and rejects symlinks and procfs magic links. Mount crossings are not
silently followed as an implementation detail: ordinary and unique mount IDs
are captured for every component and mount-boundary transitions are returned.

No path contents are read and no filesystem mutation is performed. There is
no openat(2), Docker exec, shell, or numeric-path fallback if openat2 or
STATX_MNT_ID_UNIQUE is unavailable.
"""
from __future__ import annotations

import ctypes
import errno
import os
import platform
import posixpath
import re
import stat
from dataclasses import dataclass
from typing import Any, Callable

from nginx_filesystem_inspector import FilesystemInspection, inspect_path_evidence
from nginx_statx_mount_id import get_unique_mount_id


# openat2(2) syscall number on the explicitly supported Linux ABIs.
_OPENAT2_SYSCALLS = {
    "x86_64": 437,
    "amd64": 437,
    "aarch64": 437,
    "arm64": 437,
    "riscv64": 437,
}

_RESOLVE_NO_MAGICLINKS = 0x02
_RESOLVE_NO_SYMLINKS = 0x04
_RESOLVE_BENEATH = 0x08
_RESOLVE_FLAGS = (
    _RESOLVE_BENEATH
    | _RESOLVE_NO_MAGICLINKS
    | _RESOLVE_NO_SYMLINKS
)
_FULL_CONTAINER_ID = re.compile(r"[0-9a-f]{64}\Z")


class ContainerPathTraversalError(OSError):
    """A container-relative path could not be traversed without ambiguity."""


class _OpenHow(ctypes.Structure):
    """Linux struct open_how; all fields are 64-bit unsigned integers."""

    _fields_ = (
        ("flags", ctypes.c_uint64),
        ("mode", ctypes.c_uint64),
        ("resolve", ctypes.c_uint64),
    )


@dataclass(frozen=True)
class ContainerMountBoundary:
    """A transition between two mount identities in the observed path chain."""

    parent_path: str
    component_path: str
    parent_mount_id: int
    component_mount_id: int
    parent_unique_mount_id: int
    component_unique_mount_id: int


@dataclass(frozen=True)
class ContainerFilesystemCollectionResult:
    """One complete, repeated read-only observation of a container-relative path."""

    valid: bool
    container_id: str | None
    path: str
    inspection: FilesystemInspection | None
    mount_ids: tuple[int, ...]
    unique_mount_ids: tuple[int, ...]
    mount_boundaries: tuple[ContainerMountBoundary, ...]
    diagnostics: tuple[str, ...]


@dataclass(frozen=True)
class _WalkSnapshot:
    observations: tuple[dict[str, Any], ...]
    mount_ids: tuple[int, ...]
    unique_mount_ids: tuple[int, ...]
    descriptors: tuple[int, ...]


def _openat2_syscall(
    directory_fd: int,
    component: str,
    *,
    is_directory: bool,
    syscall_fn: Any = None,
    machine: str | None = None,
    os_api: Any = os,
) -> int:
    """Open one path component with strict openat2 resolution constraints."""
    architecture = (machine or platform.machine()).lower()
    syscall_number = _OPENAT2_SYSCALLS.get(architecture)
    if syscall_number is None:
        raise ContainerPathTraversalError(
            errno.ENOSYS,
            f"openat2 syscall ABI is not allowlisted for {architecture!r}",
        )
    if isinstance(directory_fd, bool) or not isinstance(directory_fd, int) or directory_fd < 0:
        raise ContainerPathTraversalError("parent directory FD is invalid")
    if not isinstance(component, str) or not component or "/" in component or "\x00" in component:
        raise ContainerPathTraversalError("openat2 component must be one non-empty path segment")

    required_flags = ("O_PATH", "O_CLOEXEC", "O_NOFOLLOW", "O_DIRECTORY")
    if any(not hasattr(os_api, name) for name in required_flags):
        raise ContainerPathTraversalError(errno.ENOTSUP, "required Linux open flags are unavailable")

    flags = os_api.O_PATH | os_api.O_CLOEXEC | os_api.O_NOFOLLOW
    if is_directory:
        flags |= os_api.O_DIRECTORY

    how = _OpenHow(flags=flags, mode=0, resolve=_RESOLVE_FLAGS)
    encoded_component = os.fsencode(component)

    if syscall_fn is None:
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            syscall_fn = libc.syscall
            syscall_fn.restype = ctypes.c_long
        except (OSError, AttributeError) as exc:
            raise ContainerPathTraversalError(
                errno.ENOSYS, "libc syscall interface is unavailable"
            ) from exc

    ctypes.set_errno(0)
    result = syscall_fn(
        ctypes.c_long(syscall_number),
        ctypes.c_int(directory_fd),
        ctypes.c_char_p(encoded_component),
        ctypes.byref(how),
        ctypes.c_size_t(ctypes.sizeof(how)),
    )
    descriptor = int(result)
    if descriptor < 0:
        error_number = ctypes.get_errno()
        if not error_number:
            error_number = errno.EIO
        raise ContainerPathTraversalError(
            error_number,
            f"openat2 rejected component {component!r}: {os.strerror(error_number)}",
        )
    return descriptor


def _validate_relative_path(path: object) -> tuple[str, ...]:
    if (
        not isinstance(path, str)
        or not path
        or path.startswith("/")
        or path.endswith("/")
        or "\\" in path
        or "\x00" in path
        or posixpath.normpath(path) != path
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in path)
    ):
        raise ValueError(
            "path must be a normalized relative POSIX path without '.', '..', "
            "empty, absolute, backslash, or control-character components"
        )
    try:
        encoded = os.fsencode(path)
    except (UnicodeEncodeError, ValueError) as exc:
        raise ValueError("path cannot be encoded for the host filesystem") from exc
    if not encoded or len(encoded) > 4096:
        raise ValueError("path must contain between 1 and 4096 encoded bytes")

    components = tuple(path.split("/"))
    if any(component in ("", ".", "..") for component in components):
        raise ValueError("path contains an empty, dot, or parent component")
    return components


def _read_mount_id(fd: int, *, proc_root: str, os_api: Any = os) -> int:
    """Read the ordinary mnt_id for an already-open FD via the validated procfs."""
    if (
        not isinstance(proc_root, str)
        or not proc_root.startswith("/")
        or os.path.normpath(proc_root) != proc_root
    ):
        raise ContainerPathTraversalError("configured proc_root is not a normalized absolute path")

    fdinfo_path = os.path.join(proc_root, "self", "fdinfo", str(fd))
    descriptor = os_api.open(
        fdinfo_path,
        os_api.O_RDONLY | os_api.O_CLOEXEC | getattr(os_api, "O_NOFOLLOW", 0),
    )
    try:
        payload = os_api.read(descriptor, 8193)
    finally:
        os_api.close(descriptor)

    if not isinstance(payload, bytes) or len(payload) > 8192:
        raise ContainerPathTraversalError("fdinfo mount ID record is missing or oversized")
    try:
        lines = payload.decode("ascii").splitlines()
    except UnicodeDecodeError as exc:
        raise ContainerPathTraversalError("fdinfo mount ID record is not ASCII") from exc

    matches = [
        fields[1]
        for line in lines
        if line.startswith("mnt_id:")
        and len(fields := line.split()) == 2
    ]
    if len(matches) != 1 or not matches[0].isdigit() or int(matches[0]) <= 0:
        raise ContainerPathTraversalError(
            "fdinfo did not provide exactly one positive ordinary mount ID"
        )
    return int(matches[0])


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


def _revalidate_root(container_root: Any, *, stage: str) -> None:
    result = container_root.revalidate()
    if getattr(result, "valid", None) is not True:
        diagnostics = getattr(result, "diagnostics", ())
        detail = "; ".join(item for item in diagnostics if isinstance(item, str))
        raise ContainerPathTraversalError(
            f"pinned container root revalidation failed {stage}"
            + (f": {detail}" if detail else "")
        )


def _root_context(container_root: Any) -> tuple[int, tuple[int, int], str, str]:
    if getattr(container_root, "closed", True) is not False:
        raise ContainerPathTraversalError("verified container root is closed or has no open state")
    process_root = getattr(container_root, "process_root", None)
    session = getattr(container_root, "session", None)
    root_fd = getattr(process_root, "root_fd", None)
    root_identity = getattr(process_root, "root_identity", None)
    proc_root = getattr(session, "proc_root", None)
    container_id = getattr(session, "container_id", None)

    if isinstance(root_fd, bool) or not isinstance(root_fd, int) or root_fd < 0:
        raise ContainerPathTraversalError("pinned process root FD is invalid")
    if (
        not isinstance(root_identity, tuple)
        or len(root_identity) != 2
        or isinstance(root_identity[0], bool)
        or not isinstance(root_identity[0], int)
        or root_identity[0] < 0
        or isinstance(root_identity[1], bool)
        or not isinstance(root_identity[1], int)
        or root_identity[1] <= 0
    ):
        raise ContainerPathTraversalError("pinned process root identity is malformed")
    if not isinstance(proc_root, str) or not proc_root.startswith("/") or os.path.normpath(proc_root) != proc_root:
        raise ContainerPathTraversalError("Engine session proc_root is invalid")
    if not isinstance(container_id, str) or _FULL_CONTAINER_ID.fullmatch(container_id) is None:
        raise ContainerPathTraversalError("Engine session container ID is not a full lowercase ID")

    return root_fd, root_identity, proc_root, container_id


def _close_descriptors(
    descriptors: list[int] | tuple[int, ...], *, os_api: Any = os
) -> tuple[str, ...]:
    errors: list[str] = []
    for descriptor in reversed(descriptors):
        try:
            os_api.close(descriptor)
        except OSError as exc:
            errors.append(f"fd {descriptor}: {type(exc).__name__}")
    return tuple(errors)


def _walk_once(
    *,
    root_fd: int,
    root_identity: tuple[int, int],
    components: tuple[str, ...],
    proc_root: str,
    openat2_fn: Callable[[int, str, bool], int],
    mount_id_reader: Callable[[int, str], int],
    unique_mount_id_probe: Callable[[int], int],
    os_api: Any,
) -> _WalkSnapshot:
    descriptors: list[int] = []
    observations: list[dict[str, Any]] = []
    mount_ids: list[int] = []
    unique_mount_ids: list[int] = []
    try:
        root_metadata = os_api.fstat(root_fd)
        if not stat.S_ISDIR(root_metadata.st_mode):
            raise ContainerPathTraversalError("pinned process root FD is not a directory")
        observed_root_identity = (root_metadata.st_dev, root_metadata.st_ino)
        if observed_root_identity != root_identity:
            raise ContainerPathTraversalError("pinned process root FD identity differs from PR #51 identity")

        observations.append(_observation("/", root_metadata))
        mount_ids.append(mount_id_reader(root_fd, proc_root))
        unique_mount_ids.append(unique_mount_id_probe(root_fd))

        parent_fd = root_fd
        current_path = ""
        for index, component in enumerate(components):
            is_directory = index < len(components) - 1
            descriptor = openat2_fn(parent_fd, component, is_directory)
            if isinstance(descriptor, bool) or not isinstance(descriptor, int) or descriptor < 0:
                raise ContainerPathTraversalError("openat2 adapter returned an invalid FD")
            descriptors.append(descriptor)

            current_path += "/" + component
            metadata = os_api.fstat(descriptor)
            if stat.S_ISLNK(metadata.st_mode):
                raise ContainerPathTraversalError(
                    f"component {current_path!r} is a symlink; refusing resolution"
                )
            if is_directory and not stat.S_ISDIR(metadata.st_mode):
                raise ContainerPathTraversalError(
                    f"parent component {current_path!r} is not a directory"
                )

            observations.append(_observation(current_path, metadata))
            mount_ids.append(mount_id_reader(descriptor, proc_root))
            unique_mount_ids.append(unique_mount_id_probe(descriptor))
            parent_fd = descriptor

        if len(observations) != len(components) + 1:
            raise ContainerPathTraversalError("component traversal returned an incomplete chain")
        return _WalkSnapshot(
            tuple(observations),
            tuple(mount_ids),
            tuple(unique_mount_ids),
            tuple(descriptors),
        )
    except Exception as exc:
        cleanup_errors = _close_descriptors(descriptors, os_api=os_api)
        if cleanup_errors:
            raise ContainerPathTraversalError(
                f"traversal failed ({type(exc).__name__}): {exc}; "
                + "descriptor cleanup failed: " + "; ".join(cleanup_errors)
            ) from exc
        raise


def _resample_open_fds(
    *,
    root_fd: int,
    descriptors: tuple[int, ...],
    observations: tuple[dict[str, Any], ...],
    mount_ids: tuple[int, ...],
    unique_mount_ids: tuple[int, ...],
    proc_root: str,
    mount_id_reader: Callable[[int, str], int],
    unique_mount_id_probe: Callable[[int], int],
    os_api: Any,
) -> bool:
    file_descriptors = (root_fd,) + descriptors
    paths = tuple(item["path"] for item in observations)
    current_observations: list[dict[str, Any]] = []
    current_mount_ids: list[int] = []
    current_unique_mount_ids: list[int] = []
    for path, descriptor in zip(paths, file_descriptors):
        metadata = os_api.fstat(descriptor)
        current_observations.append(_observation(path, metadata))
        current_mount_ids.append(mount_id_reader(descriptor, proc_root))
        current_unique_mount_ids.append(unique_mount_id_probe(descriptor))
    return (
        tuple(current_observations) == observations
        and tuple(current_mount_ids) == mount_ids
        and tuple(current_unique_mount_ids) == unique_mount_ids
    )


def _mount_boundaries(
    observations: tuple[dict[str, Any], ...],
    mount_ids: tuple[int, ...],
    unique_mount_ids: tuple[int, ...],
) -> tuple[ContainerMountBoundary, ...]:
    boundaries: list[ContainerMountBoundary] = []
    for index in range(1, len(observations)):
        if (
            mount_ids[index - 1] != mount_ids[index]
            or unique_mount_ids[index - 1] != unique_mount_ids[index]
        ):
            boundaries.append(
                ContainerMountBoundary(
                    parent_path=observations[index - 1]["path"],
                    component_path=observations[index]["path"],
                    parent_mount_id=mount_ids[index - 1],
                    component_mount_id=mount_ids[index],
                    parent_unique_mount_id=unique_mount_ids[index - 1],
                    component_unique_mount_id=unique_mount_ids[index],
                )
            )
    return tuple(boundaries)


def collect_container_path_from_root(
    *,
    container_root: Any,
    path: object,
    expected_uid: int | None = None,
    expected_gid: int | None = None,
    reject_group_world_writable: bool = True,
    os_api: Any = os,
    openat2_fn: Callable[[int, str, bool], int] | None = None,
    mount_id_reader: Callable[[int, str], int] = _read_mount_id,
    unique_mount_id_probe: Callable[[int], int] = get_unique_mount_id,
) -> ContainerFilesystemCollectionResult:
    """Collect one container path relative to the already pinned process root.

    The root is revalidated before, between, and after two descriptor-relative
    walks. Every component is opened from its parent FD with openat2 and the
    RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS policy.
    The second walk must resolve the same object and mount identities as the
    first; the retained first-walk FDs are sampled once more before acceptance.

    Mount crossings are allowed so legitimate bind-mounted NGINX paths remain
    inspectable, but every ordinary/unique mount-ID transition is returned.
    The caller must bind those IDs to the same-session Engine mountinfo
    evidence before treating the path as an authorized managed target.
    """
    container_id = getattr(getattr(container_root, "session", None), "container_id", None)
    normalized_path = path if isinstance(path, str) else ""
    first_descriptors: tuple[int, ...] = ()
    second_descriptors: tuple[int, ...] = ()
    result: ContainerFilesystemCollectionResult | None = None

    try:
        components = _validate_relative_path(path)
        root_fd, root_identity, proc_root, container_id = _root_context(container_root)
        opener = openat2_fn or (
            lambda parent_fd, component, is_directory: _openat2_syscall(
                parent_fd, component, is_directory=is_directory, os_api=os_api
            )
        )
        reader = mount_id_reader
        if reader is _read_mount_id:
            reader = lambda descriptor, configured_proc_root: _read_mount_id(
                descriptor, proc_root=configured_proc_root, os_api=os_api
            )

        _revalidate_root(container_root, stage="before traversal")
        first = _walk_once(
            root_fd=root_fd,
            root_identity=root_identity,
            components=components,
            proc_root=proc_root,
            openat2_fn=opener,
            mount_id_reader=reader,
            unique_mount_id_probe=unique_mount_id_probe,
            os_api=os_api,
        )
        first_descriptors = first.descriptors

        _revalidate_root(container_root, stage="between repeated traversals")
        second = _walk_once(
            root_fd=root_fd,
            root_identity=root_identity,
            components=components,
            proc_root=proc_root,
            openat2_fn=opener,
            mount_id_reader=reader,
            unique_mount_id_probe=unique_mount_id_probe,
            os_api=os_api,
        )
        second_descriptors = second.descriptors

        if (
            second.observations != first.observations
            or second.mount_ids != first.mount_ids
            or second.unique_mount_ids != first.unique_mount_ids
        ):
            raise ContainerPathTraversalError(
                "container path identity or mount IDs changed between descriptor-relative walks"
            )

        second_cleanup_errors = _close_descriptors(second_descriptors, os_api=os_api)
        second_descriptors = ()
        if second_cleanup_errors:
            raise ContainerPathTraversalError(
                "second-walk descriptor cleanup failed: " + "; ".join(second_cleanup_errors)
            )

        if not _resample_open_fds(
            root_fd=root_fd,
            descriptors=first_descriptors,
            observations=first.observations,
            mount_ids=first.mount_ids,
            unique_mount_ids=first.unique_mount_ids,
            proc_root=proc_root,
            mount_id_reader=reader,
            unique_mount_id_probe=unique_mount_id_probe,
            os_api=os_api,
        ):
            raise ContainerPathTraversalError(
                "container path metadata or mount identity changed on retained descriptors"
            )

        _revalidate_root(container_root, stage="after traversal")
        inspection_path = "/" + "/".join(components)
        inspection = inspect_path_evidence(
            inspection_path,
            first.observations,
            expected_uid=expected_uid,
            expected_gid=expected_gid,
            reject_group_world_writable=reject_group_world_writable,
        )
        boundaries = _mount_boundaries(
            first.observations, first.mount_ids, first.unique_mount_ids
        )
        result = ContainerFilesystemCollectionResult(
            valid=inspection.valid,
            container_id=container_id,
            path=inspection_path,
            inspection=inspection,
            mount_ids=first.mount_ids,
            unique_mount_ids=first.unique_mount_ids,
            mount_boundaries=boundaries,
            diagnostics=inspection.diagnostics,
        )
    except Exception as exc:
        result = ContainerFilesystemCollectionResult(
            valid=False,
            container_id=container_id if isinstance(container_id, str) else None,
            path=normalized_path,
            inspection=None,
            mount_ids=(),
            unique_mount_ids=(),
            mount_boundaries=(),
            diagnostics=(
                f"container path traversal failed closed ({type(exc).__name__}): {exc}",
            ),
        )
    finally:
        cleanup_errors = (
            _close_descriptors(second_descriptors, os_api=os_api)
            + _close_descriptors(first_descriptors, os_api=os_api)
        )
        if cleanup_errors:
            existing = result.diagnostics if result is not None else ()
            result = ContainerFilesystemCollectionResult(
                valid=False,
                container_id=container_id if isinstance(container_id, str) else None,
                path=normalized_path,
                inspection=None,
                mount_ids=(),
                unique_mount_ids=(),
                mount_boundaries=(),
                diagnostics=tuple(existing) + (
                    "container path descriptor cleanup failed: " + "; ".join(cleanup_errors),
                ),
            )

    if result is None:
        return ContainerFilesystemCollectionResult(
            False, None, normalized_path, None, (), (), (),
            ("container path traversal ended without a result",),
        )
    return result
