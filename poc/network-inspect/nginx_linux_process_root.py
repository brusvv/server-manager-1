#!/usr/bin/env python3
"""Pinned, read-only handle for a Linux process root and mount namespace.

The pidfd pins process identity/lifetime. A procfs directory FD is opened
after pidfd acquisition and checked while the pidfd remains live, preventing
a numeric-PID lookup from silently binding to a replacement process. The
target mount namespace and root directory are then opened and retained.

This module does not resolve container paths or collect filesystem evidence.
Callers must bind the supplied PID to a same-session Engine inspect result and
must call revalidate() before accepting evidence collected through root_fd.
"""
from __future__ import annotations

import os
import select
import stat
from dataclasses import dataclass
from typing import Any, Callable

from nginx_linux_engine_peer import _parse_proc_stat_start_time


class ProcessRootError(OSError):
    """The process root could not be pinned and verified safely."""


def _pidfd_is_alive(pidfd: int) -> bool:
    poller = select.poll()
    poller.register(pidfd, select.POLLIN | select.POLLHUP | select.POLLERR)
    return not bool(poller.poll(0))


def _read_start_time(proc_fd: int, *, expected_pid: int, os_api: Any) -> int:
    descriptor = os_api.open(
        "stat", os_api.O_RDONLY | os_api.O_CLOEXEC | os_api.O_NOFOLLOW,
        dir_fd=proc_fd,
    )
    try:
        payload = os_api.read(descriptor, 8193)
    finally:
        os_api.close(descriptor)
    if not isinstance(payload, bytes) or len(payload) > 8192:
        raise ProcessRootError("procfs stat record is missing or oversized")
    try:
        content = payload.decode("ascii")
        pid_text, separator, _tail = content.partition(" ")
        if not separator or not pid_text.isdigit() or int(pid_text) != expected_pid:
            raise ValueError("procfs PID does not match the pinned target PID")
        return _parse_proc_stat_start_time(content)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ProcessRootError("procfs stat record is malformed") from exc


def _open_namespace_fd(proc_fd: int, *, os_api: Any) -> tuple[int, tuple[int, int]]:
    # ns/mnt is intentionally followed: opening it yields an nsfs FD whose
    # fstat identity pins the target process's mount namespace object.
    descriptor = os_api.open(
        "ns/mnt", os_api.O_RDONLY | os_api.O_CLOEXEC, dir_fd=proc_fd
    )
    try:
        metadata = os_api.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) and not stat.S_ISLNK(metadata.st_mode):
            # nsfs descriptors are commonly reported as regular files.
            if not stat.S_ISREG(metadata.st_mode):
                raise ProcessRootError("mount namespace FD has an unexpected file type")
        identity = (metadata.st_dev, metadata.st_ino)
        if identity[0] < 0 or identity[1] <= 0:
            raise ProcessRootError("mount namespace identity is invalid")
        return descriptor, identity
    except Exception:
        os_api.close(descriptor)
        raise


def _open_root_fd(proc_fd: int, *, os_api: Any) -> tuple[int, tuple[int, int]]:
    # This is the one intentional procfs magic-link traversal. Do not add
    # O_NOFOLLOW here: it would reject /proc/<pid>/root itself.
    descriptor = os_api.open(
        "root", os_api.O_PATH | os_api.O_DIRECTORY | os_api.O_CLOEXEC,
        dir_fd=proc_fd,
    )
    try:
        metadata = os_api.fstat(descriptor)
        if not stat.S_ISDIR(metadata.st_mode):
            raise ProcessRootError("target process root is not a directory")
        identity = (metadata.st_dev, metadata.st_ino)
        if identity[1] <= 0:
            raise ProcessRootError("target process root identity is invalid")
        return descriptor, identity
    except Exception:
        os_api.close(descriptor)
        raise


@dataclass
class ProcessRootHandle:
    """Owns pidfd, proc directory FD, namespace FD, and target root FD."""

    pid: int
    start_time_ticks: int
    mount_namespace_identity: tuple[int, int]
    root_identity: tuple[int, int]
    pidfd: int
    proc_fd: int
    namespace_fd: int
    root_fd: int
    os_api: Any = os
    pidfd_alive_fn: Callable[[int], bool] = _pidfd_is_alive
    closed: bool = False

    def _ensure_open(self) -> None:
        if self.closed:
            raise ProcessRootError("process root handle is already closed")

    def revalidate(self) -> bool:
        """Require the pinned process, namespace, and current root to be stable."""
        self._ensure_open()
        try:
            if not self.pidfd_alive_fn(self.pidfd):
                raise ProcessRootError("target process exited while evidence was collected")
            start_time = _read_start_time(self.proc_fd, expected_pid=self.pid, os_api=self.os_api)
            if start_time != self.start_time_ticks:
                raise ProcessRootError("target process start-time identity changed")
            namespace_fd, namespace_identity = _open_namespace_fd(
                self.proc_fd, os_api=self.os_api
            )
            try:
                if namespace_identity != self.mount_namespace_identity:
                    raise ProcessRootError("target process mount namespace changed")
            finally:
                self.os_api.close(namespace_fd)
            root_fd, root_identity = _open_root_fd(self.proc_fd, os_api=self.os_api)
            try:
                if root_identity != self.root_identity:
                    raise ProcessRootError("target process root directory changed")
            finally:
                self.os_api.close(root_fd)
            if not self.pidfd_alive_fn(self.pidfd):
                raise ProcessRootError("target process exited during identity revalidation")
            if _read_start_time(self.proc_fd, os_api=self.os_api) != self.start_time_ticks:
                raise ProcessRootError("target process identity changed during revalidation")
            return True
        except ProcessRootError:
            raise
        except (OSError, ValueError, TypeError, NotImplementedError) as exc:
            raise ProcessRootError(
                f"process root revalidation failed closed ({type(exc).__name__}): {exc}"
            ) from exc

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        errors: list[OSError] = []
        for descriptor in (self.root_fd, self.namespace_fd, self.proc_fd, self.pidfd):
            try:
                self.os_api.close(descriptor)
            except OSError as exc:
                errors.append(exc)
        if errors:
            raise ProcessRootError("one or more pinned process descriptors failed to close")

    def __enter__(self) -> "ProcessRootHandle":
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        self.close()
        return False


def open_process_root_handle(
    pid: object,
    *,
    proc_root: str = "/proc",
    os_api: Any = os,
    pidfd_open_fn: Callable[[int], int] | None = None,
    pidfd_alive_fn: Callable[[int], bool] = _pidfd_is_alive,
) -> ProcessRootHandle:
    """Open and pin one process root; unsupported platforms fail closed."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ProcessRootError("target process PID must be a positive integer")
    if not isinstance(proc_root, str) or not proc_root.startswith("/") or os.path.normpath(proc_root) != proc_root:
        raise ProcessRootError("proc_root must be a normalized absolute path")
    opener = pidfd_open_fn or getattr(os_api, "pidfd_open", None)
    if not callable(opener):
        raise ProcessRootError("pidfd_open is unavailable; refusing numeric-PID fallback")
    required = ("O_RDONLY", "O_DIRECTORY", "O_CLOEXEC", "O_NOFOLLOW", "O_PATH")
    if any(not hasattr(os_api, name) for name in required):
        raise ProcessRootError("platform lacks required Linux descriptor flags")

    pidfd = proc_fd = namespace_fd = root_fd = None
    success = False
    try:
        pidfd = opener(pid, 0)
        if isinstance(pidfd, bool) or not isinstance(pidfd, int) or pidfd < 0:
            raise ProcessRootError("pidfd_open returned an invalid descriptor")
        if not pidfd_alive_fn(pidfd):
            raise ProcessRootError("target process exited immediately after pidfd_open")

        proc_path = os.path.join(proc_root, str(pid))
        proc_fd = os_api.open(
            proc_path,
            os_api.O_RDONLY | os_api.O_DIRECTORY | os_api.O_CLOEXEC | os_api.O_NOFOLLOW,
        )
        if not pidfd_alive_fn(pidfd):
            raise ProcessRootError("target process exited while opening its procfs directory")
        start_before = _read_start_time(proc_fd, expected_pid=pid, os_api=os_api)
        namespace_fd, namespace_identity = _open_namespace_fd(proc_fd, os_api=os_api)
        root_fd, root_identity = _open_root_fd(proc_fd, os_api=os_api)
        start_after = _read_start_time(proc_fd, os_api=os_api)
        if start_before != start_after:
            raise ProcessRootError("target process changed while opening its root and namespace")
        if not pidfd_alive_fn(pidfd):
            raise ProcessRootError("target process exited while its root was being opened")

        handle = ProcessRootHandle(
            pid=pid, start_time_ticks=start_after,
            mount_namespace_identity=namespace_identity, root_identity=root_identity,
            pidfd=pidfd, proc_fd=proc_fd, namespace_fd=namespace_fd, root_fd=root_fd,
            os_api=os_api, pidfd_alive_fn=pidfd_alive_fn,
        )
        handle.revalidate()
        success = True
        return handle
    except ProcessRootError:
        raise
    except (OSError, ValueError, TypeError, NotImplementedError) as exc:
        raise ProcessRootError(
            f"cannot pin target process root ({type(exc).__name__}): {exc}"
        ) from exc
    finally:
        # Ownership transfers only after the fully revalidated handle exists.
        if not success:
            for descriptor in (root_fd, namespace_fd, proc_fd, pidfd):
                if descriptor is not None:
                    try:
                        os_api.close(descriptor)
                    except OSError:
                        pass