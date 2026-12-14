#!/usr/bin/env python3
"""Read-only Docker Engine API adapter over one peer-verified Unix socket.

The adapter opens one AF_UNIX connection, verifies SO_PEERCRED and the
rootful dockerd process identity, performs every HTTP request over that same
socket, then rechecks process and socket-path identity before returning data.
It never invokes the Docker CLI and never reconnects during the transaction.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import stat
import struct
from dataclasses import dataclass
from typing import Any, Callable

from nginx_host_evidence import EnginePeerIdentity
from nginx_linux_engine_peer import (
    ProcessSnapshot,
    SUPPORTED_DOCKER_EXECUTABLES,
    read_process_snapshot,
)

_CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_API_VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+$")
_MAX_JSON_BYTES = 1024 * 1024
_MAX_PING_BYTES = 64


@dataclass(frozen=True)
class EngineMount:
    mount_type: str
    source: str
    destination: str
    read_write: bool


@dataclass(frozen=True)
class EngineAPIResult:
    valid: bool
    socket_path: str
    peer_identity: EnginePeerIdentity | None
    engine_id: str | None
    api_version: str | None
    engine_version: str | None
    container_id: str | None
    mounts: tuple[EngineMount, ...]
    diagnostics: tuple[str, ...]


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


def _socket_metadata(lstat_fn: Callable[[str], Any], path: str) -> tuple[int, int, int, int]:
    metadata = lstat_fn(path)
    if not stat.S_ISSOCK(metadata.st_mode) or stat.S_ISLNK(metadata.st_mode):
        raise ValueError("configured Engine endpoint is not a real Unix socket")
    if metadata.st_uid != 0:
        raise ValueError("configured Engine socket must be owned by UID 0")
    if metadata.st_mode & stat.S_IWOTH:
        raise ValueError("configured Engine socket must not be world-writable")
    return metadata.st_dev, metadata.st_ino, metadata.st_uid, metadata.st_mode


def _snapshot_identity(snapshot: ProcessSnapshot, peer_pid: int,
                       peer_uid: int, peer_gid: int) -> EnginePeerIdentity:
    if snapshot.pid != peer_pid:
        raise ValueError("procfs PID does not match SO_PEERCRED PID")
    if snapshot.effective_uid != peer_uid or snapshot.effective_gid != peer_gid:
        raise ValueError("procfs effective credentials do not match SO_PEERCRED")
    if peer_uid != 0 or snapshot.effective_uid != 0:
        raise ValueError("socket peer is not a rootful daemon process")
    if snapshot.executable_path not in SUPPORTED_DOCKER_EXECUTABLES:
        raise ValueError("peer executable is outside the supported dockerd allowlist")
    if snapshot.comm != "dockerd":
        raise ValueError("peer process comm is not exactly 'dockerd'")
    if os.path.basename(snapshot.argv0) != "dockerd":
        raise ValueError("peer command-line argv[0] is not dockerd")
    return EnginePeerIdentity(
        pid=snapshot.pid,
        start_time_ticks=snapshot.start_time_ticks,
        effective_uid=snapshot.effective_uid,
        effective_gid=snapshot.effective_gid,
        executable_path=snapshot.executable_path,
    )


def _read_response(connection: http.client.HTTPConnection, path: str,
                   *, json_response: bool, max_bytes: int) -> Any:
    connection.request(
        "GET",
        path,
        headers={
            "Host": "localhost",
            "Accept": "application/json" if json_response else "text/plain",
            "Connection": "keep-alive",
        },
    )
    response = connection.getresponse()
    if response.status != 200:
        raise ValueError(f"Engine API {path} returned HTTP {response.status}")
    length = response.getheader("Content-Length")
    transfer_encoding = response.getheader("Transfer-Encoding", "")
    if length is None and transfer_encoding.lower() != "chunked":
        raise ValueError(f"Engine API {path} response has no bounded HTTP body framing")
    if response.will_close:
        raise ValueError(f"Engine API {path} did not keep the verified socket alive")
    if length is not None:
        try:
            parsed_length = int(length)
        except ValueError as exc:
            raise ValueError(f"Engine API {path} has invalid Content-Length") from exc
        if parsed_length < 0:
            raise ValueError(f"Engine API {path} has invalid Content-Length")
        if parsed_length > max_bytes:
            raise ValueError(f"Engine API {path} response exceeds size limit")
    body = response.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise ValueError(f"Engine API {path} response exceeds size limit")
    if json_response:
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Engine API {path} returned invalid JSON") from exc
    return body


def _validate_mounts(value: object) -> tuple[EngineMount, ...]:
    if not isinstance(value, list):
        raise ValueError("container inspect Mounts must be an array")
    mounts: list[EngineMount] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise ValueError(f"container inspect Mounts[{index}] must be an object")
        mount_type = item.get("Type")
        source = item.get("Source")
        destination = item.get("Destination")
        read_write = item.get("RW")
        if not isinstance(mount_type, str) or not mount_type:
            raise ValueError(f"container inspect Mounts[{index}].Type is invalid")
        if not isinstance(source, str) or not source.startswith("/") or source == "/" or os.path.normpath(source) != source or "\\" in source:
            raise ValueError(f"container inspect Mounts[{index}].Source is not a normalized absolute path")
        if not isinstance(destination, str) or not destination.startswith("/") or destination == "/" or os.path.normpath(destination) != destination or "\\" in destination:
            raise ValueError(f"container inspect Mounts[{index}].Destination is not a normalized absolute path")
        if not isinstance(read_write, bool):
            raise ValueError(f"container inspect Mounts[{index}].RW must be boolean")
        mounts.append(EngineMount(mount_type, source, destination, read_write))
    return tuple(mounts)


def inspect_container_over_verified_socket(
    socket_path: object,
    container_id: object,
    *,
    socket_factory: Callable[..., Any] = socket.socket,
    proc_reader: Callable[[int], ProcessSnapshot] = read_process_snapshot,
    lstat_fn: Callable[[str], Any] = os.lstat,
    collector_euid_fn: Callable[[], int] = os.geteuid,
    peercred_level: int | None = None,
    peercred_option: int | None = None,
    http_connection_factory: Callable[..., http.client.HTTPConnection] = http.client.HTTPConnection,
) -> EngineAPIResult:
    """Read Engine identity, API version and container mounts via one socket.

    The socket is verified before any HTTP request. The same socket object is
    installed into one HTTPConnection and retained for /version, /info and
    /containers/<full-id>/json. Process and socket path identities are checked
    again before success is returned. All unsupported conditions fail closed.
    """
    path = str(socket_path)
    errors: list[str] = []
    if not _normalized_socket_path(socket_path):
        return EngineAPIResult(False, path, None, None, None, None, None, (),
                               ("socket_path must be a normalized absolute non-root path",))
    if not isinstance(container_id, str) or not _CONTAINER_ID_RE.fullmatch(container_id):
        return EngineAPIResult(False, path, None, None, None, None, None, (),
                               ("container_id must be a full lowercase 64-character ID",))
    try:
        if collector_euid_fn() != 0:
            raise ValueError("collector must run with effective UID 0")
        socket_before = _socket_metadata(lstat_fn, path)
    except Exception as exc:
        return EngineAPIResult(False, path, None, None, None, None, None, (),
                               (f"preflight failed closed ({type(exc).__name__}): {exc}",))

    level = socket.SOL_SOCKET if peercred_level is None else peercred_level
    option = getattr(socket, "SO_PEERCRED", None) if peercred_option is None else peercred_option
    if option is None:
        return EngineAPIResult(False, path, None, None, None, None, None, (),
                               ("Linux SO_PEERCRED is unavailable",))

    raw_socket = None
    connection = None
    peer_identity = None
    engine_id = api_version = engine_version = None
    observed_container_id = None
    mounts: tuple[EngineMount, ...] = ()
    try:
        raw_socket = socket_factory(socket.AF_UNIX, socket.SOCK_STREAM)
        raw_socket.settimeout(3.0)
        raw_socket.connect(path)
        credentials = raw_socket.getsockopt(level, option, struct.calcsize("3i"))
        if not isinstance(credentials, (bytes, bytearray)) or len(credentials) != struct.calcsize("3i"):
            raise ValueError("SO_PEERCRED returned an invalid credential payload")
        peer_pid, peer_uid, peer_gid = struct.unpack("3i", credentials)
        if peer_pid <= 0 or peer_uid < 0 or peer_gid < 0:
            raise ValueError("SO_PEERCRED returned invalid peer credentials")

        initial_snapshot = proc_reader(peer_pid)
        confirm_snapshot = proc_reader(peer_pid)
        if initial_snapshot != confirm_snapshot:
            raise ValueError("peer process identity changed during initial verification")
        peer_identity = _snapshot_identity(initial_snapshot, peer_pid, peer_uid, peer_gid)

        connection = http_connection_factory("localhost", timeout=3.0)
        connection.sock = raw_socket

        version_data = _read_response(connection, "/version", json_response=True,
                                      max_bytes=_MAX_JSON_BYTES)
        if not isinstance(version_data, dict):
            raise ValueError("Engine /version response must be a JSON object")
        api_version = version_data.get("ApiVersion")
        engine_version = version_data.get("Version")
        if not isinstance(api_version, str) or not _API_VERSION_RE.fullmatch(api_version):
            raise ValueError("Engine /version ApiVersion is missing or malformed")
        if not isinstance(engine_version, str) or not engine_version.strip():
            raise ValueError("Engine /version Version is missing or malformed")

        prefix = f"/v{api_version}"
        info_data = _read_response(connection, prefix + "/info",
                                   json_response=True, max_bytes=_MAX_JSON_BYTES)
        if not isinstance(info_data, dict):
            raise ValueError("Engine /info response must be a JSON object")
        engine_id = info_data.get("ID")
        if not isinstance(engine_id, str) or not engine_id.strip():
            raise ValueError("Engine /info ID is missing or malformed")

        container_data = _read_response(
            connection,
            prefix + "/containers/" + container_id + "/json",
            json_response=True,
            max_bytes=_MAX_JSON_BYTES,
        )
        if not isinstance(container_data, dict):
            raise ValueError("container inspect response must be a JSON object")
        observed_container_id = container_data.get("Id")
        if observed_container_id != container_id:
            raise ValueError("Engine returned a different container ID")
        mounts = _validate_mounts(container_data.get("Mounts"))

        final_snapshot = proc_reader(peer_pid)
        final_identity = _snapshot_identity(final_snapshot, peer_pid, peer_uid, peer_gid)
        if final_identity != peer_identity:
            raise ValueError("Engine peer process identity changed during API transaction")
        socket_after = _socket_metadata(lstat_fn, path)
        if socket_after != socket_before:
            raise ValueError("Engine socket path changed during API transaction")
        if connection.sock is not raw_socket:
            raise ValueError("HTTP connection no longer references the verified Unix socket")

        return EngineAPIResult(
            True, path, peer_identity, engine_id, api_version, engine_version,
            observed_container_id, mounts, (),
        )
    except (OSError, ValueError, TypeError, struct.error, http.client.HTTPException) as exc:
        errors.append(f"Engine API transaction failed closed ({type(exc).__name__}): {exc}")
    except Exception as exc:
        errors.append(f"Engine API transaction failed closed ({type(exc).__name__})")
    finally:
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass
        elif raw_socket is not None:
            try:
                raw_socket.close()
            except OSError:
                pass

    return EngineAPIResult(
        False, path, peer_identity, engine_id, api_version, engine_version,
        observed_container_id, mounts, tuple(errors),
    )
