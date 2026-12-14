#!/usr/bin/env python3
"""Fail-closed proof that a procfs instance represents the collector PID namespace.

The probe deliberately does not translate arbitrary PIDs. It verifies the
collector's own procfs view before any Docker inspect PID can be resolved.
"""
from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from typing import Any, Callable


class ProcfsPidNamespaceError(OSError):
    """The configured procfs view cannot be bound to the collector."""


@dataclass(frozen=True)
class ProcfsPidNamespaceIdentity:
    collector_pid: int
    procfs_self_pid: int
    namespace_device: int
    namespace_inode: int


def _parse_nspid(status: bytes, *, expected_pid: int) -> tuple[int, ...]:
    if not isinstance(status, bytes) or len(status) > 65536:
        raise ProcfsPidNamespaceError("procfs self status is missing or oversized")
    try:
        text = status.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ProcfsPidNamespaceError("procfs self status is not ASCII") from exc
    values: list[tuple[int, ...]] = []
    for line in text.splitlines():
        key, separator, raw = line.partition(":")
        if key != "NSpid":
            continue
        if not separator:
            raise ProcfsPidNamespaceError("procfs NSpid record is malformed")
        fields = raw.split()
        if not fields or any(not re.fullmatch(r"[1-9][0-9]*", item) for item in fields):
            raise ProcfsPidNamespaceError("procfs NSpid values are malformed")
        values.append(tuple(int(item) for item in fields))
    if len(values) != 1:
        raise ProcfsPidNamespaceError("procfs self status must contain exactly one NSpid record")
    result = values[0]
    if len(result) != 1 or result[0] != expected_pid:
        raise ProcfsPidNamespaceError(
            "procfs PID namespace differs from the collector or exposes a nested PID hierarchy"
        )
    return result


def _read_at(root_fd: int, relative_path: str, *, os_api: Any, limit: int = 65536) -> bytes:
    descriptor = os_api.open(
        relative_path, os_api.O_RDONLY | os_api.O_CLOEXEC, dir_fd=root_fd
    )
    try:
        payload = os_api.read(descriptor, limit + 1)
    finally:
        os_api.close(descriptor)
    if not isinstance(payload, bytes) or len(payload) > limit:
        raise ProcfsPidNamespaceError("procfs identity record is missing or oversized")
    return payload


def _open_pid_namespace(root_fd: int, relative_path: str, *, os_api: Any) -> tuple[int, int]:
    descriptor = os_api.open(
        relative_path, os_api.O_RDONLY | os_api.O_CLOEXEC, dir_fd=root_fd
    )
    try:
        metadata = os_api.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise ProcfsPidNamespaceError("PID namespace descriptor has an unexpected file type")
        identity = (metadata.st_dev, metadata.st_ino)
        if identity[0] < 0 or identity[1] <= 0:
            raise ProcfsPidNamespaceError("PID namespace identity is invalid")
        return identity
    finally:
        os_api.close(descriptor)


def probe_procfs_pid_namespace(
    proc_root: object = "/proc",
    *,
    collector_pid: int | None = None,
    os_api: Any = os,
    readlink_fn: Callable[..., str] | None = None,
) -> ProcfsPidNamespaceIdentity:
    """Prove that proc_root is mounted for the collector's exact PID namespace.

    Requires /proc/self to resolve to getpid(), a single NSpid value equal to
    getpid(), and matching namespace-object identities through both procfs
    self and the numeric PID directory. The procfs root itself is opened
    without following a symlink. No namespace translation fallback exists.
    """
    if (
        not isinstance(proc_root, str)
        or not proc_root.startswith("/")
        or proc_root == "/"
        or os.path.normpath(proc_root) != proc_root
        or "\\" in proc_root
        or any(part in ("", ".", "..") for part in proc_root.split("/")[1:])
    ):
        raise ProcfsPidNamespaceError("proc_root must be a normalized absolute non-root path")

    pid = os.getpid() if collector_pid is None else collector_pid
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ProcfsPidNamespaceError("collector PID must be a positive integer")
    if collector_pid is None and pid != os.getpid():
        raise ProcfsPidNamespaceError("collector PID changed during procfs probe")

    required = ("O_RDONLY", "O_DIRECTORY", "O_CLOEXEC", "O_NOFOLLOW")
    if any(not hasattr(os_api, name) for name in required):
        raise ProcfsPidNamespaceError("platform lacks required procfs descriptor flags")
    link_reader = readlink_fn or os_api.readlink
    root_fd = None
    try:
        root_fd = os_api.open(
            proc_root,
            os_api.O_RDONLY | os_api.O_DIRECTORY | os_api.O_CLOEXEC | os_api.O_NOFOLLOW,
        )
        self_before = link_reader("self", dir_fd=root_fd)
        if not isinstance(self_before, str) or not re.fullmatch(r"[1-9][0-9]*", self_before):
            raise ProcfsPidNamespaceError("procfs self link is not a numeric PID")
        self_pid = int(self_before)
        if self_pid != pid:
            raise ProcfsPidNamespaceError("procfs self PID does not match collector getpid()")

        status_before = _read_at(root_fd, "self/status", os_api=os_api)
        nspid_before = _parse_nspid(status_before, expected_pid=pid)
        self_namespace = _open_pid_namespace(root_fd, "self/ns/pid", os_api=os_api)
        numeric_namespace = _open_pid_namespace(root_fd, f"{pid}/ns/pid", os_api=os_api)
        if self_namespace != numeric_namespace:
            raise ProcfsPidNamespaceError("procfs self and numeric PID namespace identities differ")

        status_after = _read_at(root_fd, "self/status", os_api=os_api)
        nspid_after = _parse_nspid(status_after, expected_pid=pid)
        self_after = link_reader("self", dir_fd=root_fd)
        if self_after != self_before or nspid_after != nspid_before:
            raise ProcfsPidNamespaceError("procfs self identity changed during the probe")
        if collector_pid is None and os.getpid() != pid:
            raise ProcfsPidNamespaceError("collector PID changed during procfs probe")

        return ProcfsPidNamespaceIdentity(
            collector_pid=pid,
            procfs_self_pid=self_pid,
            namespace_device=self_namespace[0],
            namespace_inode=self_namespace[1],
        )
    except ProcfsPidNamespaceError:
        raise
    except (OSError, ValueError, TypeError, AttributeError, NotImplementedError) as exc:
        raise ProcfsPidNamespaceError(
            f"procfs PID namespace probe failed closed ({type(exc).__name__}): {exc}"
        ) from exc
    finally:
        if root_fd is not None:
            os_api.close(root_fd)
