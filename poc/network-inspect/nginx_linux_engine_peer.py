#!/usr/bin/env python3
"""Read-only Linux probe for the peer of a direct Docker Unix socket.

This stage verifies a narrow process-identity profile only. It does not issue
Engine API requests, prove host integrity, authenticate evidence, or authorize
configuration changes. Unsupported or ambiguous arrangements fail closed.
"""
from __future__ import annotations

import os
import socket
import stat
import struct
from dataclasses import dataclass
from typing import Any, Callable

from nginx_host_evidence import EnginePeerIdentity

SUPPORTED_DOCKER_EXECUTABLES = frozenset({
    "/usr/bin/dockerd",
    "/usr/sbin/dockerd",
    "/usr/local/bin/dockerd",
})


@dataclass(frozen=True)
class ProcessSnapshot:
    pid: int
    start_time_ticks: int
    effective_uid: int
    effective_gid: int
    executable_path: str
    comm: str
    argv0: str
    cgroup: str
    pid_namespace_identity: tuple[int, int] | None = None


@dataclass(frozen=True)
class EnginePeerProbeResult:
    valid: bool
    socket_path: str
    peer_identity: EnginePeerIdentity | None
    diagnostics: tuple[str, ...]


def _parse_proc_stat_start_time(content: str) -> int:
    """Parse field 22 without assuming the comm field has no spaces/parentheses."""
    close = content.rfind(")")
    if close < 0:
        raise ValueError("malformed /proc/<pid>/stat comm field")
    fields = content[close + 1:].strip().split()
    # The tail begins at field 3 (state), so field 22 is offset 19.
    if len(fields) <= 19:
        raise ValueError("missing start-time field in /proc/<pid>/stat")
    value = int(fields[19])
    if value <= 0:
        raise ValueError("process start time must be positive")
    return value


def _read_status_ids(content: str) -> tuple[int, int]:
    values: dict[str, tuple[int, ...]] = {}
    for line in content.splitlines():
        key, separator, raw = line.partition(":")
        if not separator or key not in ("Uid", "Gid"):
            continue
        parsed = tuple(int(item) for item in raw.split())
        if len(parsed) != 4:
            raise ValueError(f"malformed {key} line in /proc status")
        values[key] = parsed
    if "Uid" not in values or "Gid" not in values:
        raise ValueError("missing Uid/Gid in /proc status")
    return values["Uid"][1], values["Gid"][1]


def read_process_snapshot(pid: int, *, proc_root: str = "/proc",
                          readlink: Callable[[str], str] = os.readlink) -> ProcessSnapshot:
    """Read one process identity snapshot from procfs; no process is signalled."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError("peer PID must be a positive integer")
    base = os.path.join(proc_root, str(pid))
    with open(os.path.join(base, "stat"), "r", encoding="ascii") as handle:
        start_before = _parse_proc_stat_start_time(handle.read())
    with open(os.path.join(base, "status"), "r", encoding="ascii") as handle:
        effective_uid, effective_gid = _read_status_ids(handle.read())
    executable = readlink(os.path.join(base, "exe"))
    with open(os.path.join(base, "comm"), "r", encoding="utf-8") as handle:
        comm = handle.read().rstrip("\n")
    with open(os.path.join(base, "cmdline"), "rb") as handle:
        argv = handle.read().split(b"\0")
    argv0 = argv[0].decode("utf-8", errors="strict") if argv and argv[0] else ""
    with open(os.path.join(base, "cgroup"), "r", encoding="utf-8") as handle:
        cgroup = handle.read().strip()
    namespace_path = os.path.join(base, "ns", "pid")
    namespace_before = os.stat(namespace_path)
    if not stat.S_ISREG(namespace_before.st_mode) or namespace_before.st_ino <= 0:
        raise ValueError("peer PID namespace identity is invalid")
    with open(os.path.join(base, "stat"), "r", encoding="ascii") as handle:
        start_after = _parse_proc_stat_start_time(handle.read())
    namespace_after = os.stat(namespace_path)
    namespace_identity_before = (namespace_before.st_dev, namespace_before.st_ino)
    namespace_identity_after = (namespace_after.st_dev, namespace_after.st_ino)
    if namespace_identity_before != namespace_identity_after:
        raise ValueError("peer PID namespace changed while its identity was being read")
    if start_before != start_after:
        raise ValueError("peer process changed while its identity was being read")
    return ProcessSnapshot(
        pid=pid,
        start_time_ticks=start_after,
        effective_uid=effective_uid,
        effective_gid=effective_gid,
        executable_path=executable,
        comm=comm,
        argv0=argv0,
        cgroup=cgroup,
        pid_namespace_identity=namespace_identity_after,
    )


def _normalized_socket_path(path: object) -> bool:
    return (
        isinstance(path, str)
        and bool(path)
        and path.startswith("/")
        and path != "/"
        and os.path.normpath(path) == path
        and "\\" not in path
        and all(part not in ("", ".", "..") for part in path.split("/")[1:])
    )


def probe_engine_peer(
    socket_path: object,
    *,
    socket_factory: Callable[..., Any] = socket.socket,
    proc_reader: Callable[[int], ProcessSnapshot] = read_process_snapshot,
    lstat_fn: Callable[[str], Any] = os.lstat,
    collector_euid_fn: Callable[[], int] = os.geteuid,
    peercred_level: int | None = None,
    peercred_option: int | None = None,
) -> EnginePeerProbeResult:
    """Connect to one direct Unix socket and validate its rootful dockerd peer.

    The socket is used only for connect()+SO_PEERCRED; no HTTP/API request is
    sent. A later stage must use this same verified connection for Engine API
    calls and revalidate the process identity after the request.
    """
    errors: list[str] = []
    if not _normalized_socket_path(socket_path):
        return EnginePeerProbeResult(
            False, str(socket_path), None,
            ("socket_path must be a normalized absolute non-root path",),
        )
    path = socket_path

    if not callable(collector_euid_fn):
        return EnginePeerProbeResult(False, path, None,
                                     ("collector effective-UID probe is unavailable",))
    try:
        if collector_euid_fn() != 0:
            errors.append("collector must run with effective UID 0")
    except Exception as exc:
        errors.append(f"cannot determine collector effective UID ({type(exc).__name__})")

    try:
        before = lstat_fn(path)
        if not stat.S_ISSOCK(before.st_mode):
            errors.append("configured Engine endpoint is not a Unix socket")
        if stat.S_ISLNK(before.st_mode):
            errors.append("configured Engine socket path must not be a symlink")
        if before.st_uid != 0:
            errors.append("configured Engine socket must be owned by UID 0")
        if before.st_mode & stat.S_IWOTH:
            errors.append("configured Engine socket must not be world-writable")
    except OSError as exc:
        errors.append(f"cannot inspect Engine socket path ({type(exc).__name__})")
        before = None

    if errors:
        return EnginePeerProbeResult(False, path, None, tuple(errors))

    level = socket.SOL_SOCKET if peercred_level is None else peercred_level
    option = getattr(socket, "SO_PEERCRED", None) if peercred_option is None else peercred_option
    if option is None:
        return EnginePeerProbeResult(False, path, None,
                                     ("Linux SO_PEERCRED is unavailable",))

    connection = None
    try:
        connection = socket_factory(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(2.0)
        connection.connect(path)
        raw_credentials = connection.getsockopt(level, option, struct.calcsize("3i"))
        if not isinstance(raw_credentials, (bytes, bytearray)) or len(raw_credentials) != struct.calcsize("3i"):
            raise ValueError("SO_PEERCRED returned an invalid credential payload")
        peer_pid, peer_uid, peer_gid = struct.unpack("3i", raw_credentials)
        if peer_pid <= 0 or peer_uid < 0 or peer_gid < 0:
            raise ValueError("SO_PEERCRED returned invalid peer credentials")

        first = proc_reader(peer_pid)
        second = proc_reader(peer_pid)
        if first != second:
            raise ValueError("peer process identity changed during the probe")
        if first.pid != peer_pid:
            raise ValueError("procfs PID does not match SO_PEERCRED PID")
        if first.effective_uid != peer_uid or first.effective_gid != peer_gid:
            raise ValueError("procfs effective credentials do not match SO_PEERCRED")
        if peer_uid != 0 or first.effective_uid != 0:
            raise ValueError("socket peer is not a rootful daemon process")
        if first.executable_path not in SUPPORTED_DOCKER_EXECUTABLES:
            raise ValueError("peer executable is outside the supported dockerd allowlist")
        if first.comm != "dockerd":
            raise ValueError("peer process comm is not exactly 'dockerd'")
        if os.path.basename(first.argv0) != "dockerd":
            raise ValueError("peer command-line argv[0] is not dockerd")

        after = lstat_fn(path)
        if (
            before.st_dev != after.st_dev
            or before.st_ino != after.st_ino
            or before.st_uid != after.st_uid
            or before.st_mode != after.st_mode
        ):
            raise ValueError("Engine socket path changed during peer verification")

        identity = EnginePeerIdentity(
            pid=first.pid,
            start_time_ticks=first.start_time_ticks,
            effective_uid=first.effective_uid,
            effective_gid=first.effective_gid,
            executable_path=first.executable_path,
        )
        return EnginePeerProbeResult(True, path, identity, ())
    except (OSError, ValueError, TypeError, struct.error) as exc:
        errors.append(f"Engine peer verification failed closed ({type(exc).__name__}): {exc}")
        return EnginePeerProbeResult(False, path, None, tuple(errors))
    except Exception as exc:
        errors.append(f"Engine peer verification failed closed ({type(exc).__name__})")
        return EnginePeerProbeResult(False, path, None, tuple(errors))
    finally:
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass
