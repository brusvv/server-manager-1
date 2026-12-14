#!/usr/bin/env python3
"""Persistent peer-verified Docker Engine session with constrained stat exec.

This module deliberately exposes only GNU-stat operations, not arbitrary
container command execution. All HTTP requests reuse the same Unix socket
whose SO_PEERCRED identity was verified at session creation.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import struct
from dataclasses import dataclass
from typing import Any, Callable

from nginx_linux_engine_api import (
    EngineAPIResult,
    _read_response,
    _snapshot_identity,
    _socket_metadata,
    _validate_mounts,
)
from nginx_linux_engine_peer import ProcessSnapshot, read_process_snapshot
from nginx_linux_procfs_pid_namespace import probe_procfs_pid_namespace

_CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_EXEC_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_RESPONSE_BYTES = 1024 * 1024
_MAX_STAT_OUTPUT_BYTES = 64 * 1024
_MAX_MOUNTINFO_OUTPUT_BYTES = 256 * 1024
_STAT_FORMAT = "%f %u %g %d %i"
_MOUNTINFO_SNAPSHOT_COMMAND = 'set -eu; before=$(stat -Lc "%d %i" "/proc/$$/ns/mnt"); printf "SMNS1 %s\\n" "$before"; cat "/proc/$$/mountinfo"; printf "\\nSMNS1-END %s\\n" "$(stat -Lc "%d %i" "/proc/$$/ns/mnt")"'
_STAT_PATH_SNAPSHOT_COMMAND = 'set -eu; exec 3< "$1"; before=$(stat -Lc "%d %i" "/proc/self/ns/mnt"); mnt_id=$(sed -n \'s/^mnt_id:[[:space:]]*//p\' "/proc/self/fdinfo/3"); case "$mnt_id" in ""|*[!0-9]*) exit 1;; esac; printf "SMST2 %s %s\\n" "$before" "$mnt_id"; stat -Lc "%f %u %g %d %i" "/proc/self/fd/3"; printf "SMST2-END %s\\n" "$(stat -Lc "%d %i" "/proc/self/ns/mnt")"'


@dataclass(frozen=True)
class EngineExecResult:
    valid: bool
    exit_code: int | None
    stdout: bytes
    stderr: bytes
    diagnostics: tuple[str, ...]


@dataclass(frozen=True)
class EngineSessionOpenResult:
    valid: bool
    session: "VerifiedEngineSession | None"
    engine_result: EngineAPIResult | None
    diagnostics: tuple[str, ...]


@dataclass(frozen=True)
class ContainerProcessIdentity:
    container_id: str
    running: bool
    pid: int
    mounts: tuple[Any, ...]


@dataclass(frozen=True)
class ContainerProcessRevalidationResult:
    valid: bool
    identity: ContainerProcessIdentity | None
    diagnostics: tuple[str, ...]


def _container_process_identity(data: object, expected_container_id: str) -> ContainerProcessIdentity:
    if not isinstance(data, dict):
        raise ValueError("container inspect response must be a JSON object")
    if data.get("Id") != expected_container_id:
        raise ValueError("Engine returned a different or malformed container ID")
    state = data.get("State")
    if not isinstance(state, dict):
        raise ValueError("container inspect State must be an object")
    running = state.get("Running")
    if running is not True:
        raise ValueError("container State.Running must be exactly true")
    pid = state.get("Pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError("container State.Pid must be a positive integer")
    mounts = _validate_mounts(data.get("Mounts"))
    return ContainerProcessIdentity(expected_container_id, running, pid, mounts)


def _decode_multiplexed_stream(payload: bytes, *, max_bytes: int = _MAX_STAT_OUTPUT_BYTES) -> tuple[bytes, bytes]:
    """Decode Docker's 8-byte framed stdout/stderr stream (TTY=false)."""
    if not isinstance(payload, bytes):
        raise ValueError("Docker exec stream must be bytes")
    stdout = bytearray()
    stderr = bytearray()
    offset = 0
    while offset < len(payload):
        if len(payload) - offset < 8:
            raise ValueError("Docker exec stream has a truncated frame header")
        stream_type = payload[offset]
        if payload[offset + 1:offset + 4] != b"\0\0\0":
            raise ValueError("Docker exec stream frame has nonzero reserved bytes")
        frame_size = struct.unpack(">I", payload[offset + 4:offset + 8])[0]
        offset += 8
        if frame_size > max_bytes or offset + frame_size > len(payload):
            raise ValueError("Docker exec stream frame size is invalid or exceeds limit")
        frame = payload[offset:offset + frame_size]
        offset += frame_size
        if stream_type == 1:
            stdout.extend(frame)
        elif stream_type == 2:
            stderr.extend(frame)
        else:
            raise ValueError("Docker exec stream contains an unknown stream type")
        if len(stdout) + len(stderr) > max_bytes:
            raise ValueError("Docker exec output exceeds size limit")
    return bytes(stdout), bytes(stderr)


class VerifiedEngineSession:
    """One live, peer-verified Engine connection; close it after collection."""

    def __init__(
        self,
        *,
        socket_path: str,
        container_id: str,
        peer_pid: int,
        peer_uid: int,
        peer_gid: int,
        peer_identity: Any,
        socket_metadata: tuple[int, int, int, int],
        connection: http.client.HTTPConnection,
        raw_socket: Any,
        proc_reader: Callable[[int], ProcessSnapshot],
        lstat_fn: Callable[[str], Any],
        engine_result: EngineAPIResult,
        peer_pid_namespace_identity: tuple[int, int],
        container_process_identity: ContainerProcessIdentity,
        proc_root: str,
    ) -> None:
        self.socket_path = socket_path
        self.container_id = container_id
        self.peer_pid = peer_pid
        self.peer_uid = peer_uid
        self.peer_gid = peer_gid
        self.peer_identity = peer_identity
        self.socket_metadata = socket_metadata
        self.connection = connection
        self.raw_socket = raw_socket
        self.proc_reader = proc_reader
        self.lstat_fn = lstat_fn
        self.engine_result = engine_result
        self.peer_pid_namespace_identity = peer_pid_namespace_identity
        self.container_process_identity = container_process_identity
        self.proc_root = proc_root
        self.closed = False

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        max_bytes: int = _MAX_RESPONSE_BYTES,
    ) -> bytes:
        if self.closed:
            raise ValueError("verified Engine session is already closed")
        headers = {
            "Host": "localhost",
            "Accept": "application/json, application/vnd.docker.raw-stream",
            "Connection": "keep-alive",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        self.connection.request(method, path, body=body, headers=headers)
        response = self.connection.getresponse()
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
        payload = response.read(max_bytes + 1)
        if len(payload) > max_bytes:
            raise ValueError(f"Engine API {path} response exceeds size limit")
        return payload

    def _request_json(self, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
        raw = self._request(method, path, body=body)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Engine API {path} returned invalid JSON") from exc

    def _run_fixed_readonly_exec(
        self, argv: list[str], *, operation: str,
        max_output_bytes: int = _MAX_STAT_OUTPUT_BYTES,
    ) -> EngineExecResult:
        """Execute one internal fixed read-only command; never accepts caller argv."""
        try:
            create = self._request_json(
                "POST",
                f"/v{self.engine_result.api_version}/containers/{self.container_id}/exec",
                {
                    "AttachStdin": False,
                    "AttachStdout": True,
                    "AttachStderr": True,
                    "Tty": False,
                    "Cmd": argv,
                },
            )
            if not isinstance(create, dict):
                raise ValueError("Engine exec-create response must be a JSON object")
            exec_id = create.get("Id")
            if not isinstance(exec_id, str) or not _EXEC_ID_RE.fullmatch(exec_id):
                raise ValueError("Engine exec-create returned an invalid exec ID")

            stream = self._request(
                "POST",
                f"/v{self.engine_result.api_version}/exec/{exec_id}/start",
                body=json.dumps({"Detach": False, "Tty": False}).encode("utf-8"),
                max_bytes=max_output_bytes + 1024,
            )
            stdout, stderr = _decode_multiplexed_stream(stream, max_bytes=max_output_bytes)

            inspect = self._request_json(
                "GET", f"/v{self.engine_result.api_version}/exec/{exec_id}/json"
            )
            if not isinstance(inspect, dict):
                raise ValueError("Engine exec-inspect response must be a JSON object")
            if inspect.get("Running") is not False:
                raise ValueError("Engine exec process is still running or has unknown state")
            exit_code = inspect.get("ExitCode")
            if isinstance(exit_code, bool) or not isinstance(exit_code, int):
                raise ValueError("Engine exec-inspect ExitCode is invalid")
            if exit_code != 0:
                return EngineExecResult(
                    False, exit_code, stdout, stderr,
                    (f"{operation} exec exited with code {exit_code}",),
                )
            if stderr:
                return EngineExecResult(
                    False, exit_code, stdout, stderr,
                    (f"{operation} exec produced stderr despite a successful exit",),
                )
            return EngineExecResult(True, exit_code, stdout, stderr, ())
        except (OSError, ValueError, TypeError, http.client.HTTPException) as exc:
            return EngineExecResult(
                False, None, b"", b"",
                (f"read-only {operation} exec failed closed ({type(exc).__name__}): {exc}",),
            )
        except Exception as exc:
            return EngineExecResult(
                False, None, b"", b"",
                (f"read-only {operation} exec failed closed ({type(exc).__name__})",),
            )

    def reinspect_container_process(self) -> ContainerProcessRevalidationResult:
        """Re-inspect the exact container on this socket and reject identity drift."""
        try:
            current_data = self._request_json(
                "GET",
                f"/v{self.engine_result.api_version}/containers/{self.container_id}/json",
            )
            current = _container_process_identity(current_data, self.container_id)
            if current != self.container_process_identity:
                raise ValueError(
                    "container identity drifted: ID, Running, PID, or mounts changed"
                )
            return ContainerProcessRevalidationResult(True, current, ())
        except (OSError, ValueError, TypeError, http.client.HTTPException) as exc:
            return ContainerProcessRevalidationResult(
                False, None,
                (f"same-session container reinspection failed closed ({type(exc).__name__}): {exc}",),
            )
        except Exception as exc:
            return ContainerProcessRevalidationResult(
                False, None,
                (f"same-session container reinspection failed closed ({type(exc).__name__})",),
            )

    def run_stat_version(self) -> EngineExecResult:
        """Run only the GNU-stat version probe."""
        return self._run_fixed_readonly_exec(["stat", "--version"], operation="GNU stat")

    def run_stat_path(self, path: object) -> EngineExecResult:
        """Run fixed-format stat for one normalized absolute path."""
        if (
            not isinstance(path, str)
            or not path.startswith("/")
            or os.path.normpath(path) != path
            or "\\" in path
            or (path != "/" and any(part in ("", ".", "..") for part in path.split("/")[1:]))
            or any(ord(char) < 32 or ord(char) == 127 for char in path)
        ):
            return EngineExecResult(
                False, None, b"", b"",
                ("stat path must be a normalized absolute non-root path without control characters",),
            )
        return self._run_fixed_readonly_exec(["stat", "-c", _STAT_FORMAT, "--", path], operation="GNU stat")

    def run_stat_path_snapshot(self, path: object) -> EngineExecResult:
        """Stat one fixed path and bind its metadata to the shell mount namespace."""
        if (
            not isinstance(path, str) or not path.startswith("/")
            or os.path.normpath(path) != path or "\\" in path
            or (path != "/" and any(part in ("", ".", "..") for part in path.split("/")[1:]))
            or any(ord(char) < 32 or ord(char) == 127 for char in path)
        ):
            return EngineExecResult(False, None, b"", b"", ("stat snapshot path must be a normalized absolute path",))
        return self._run_fixed_readonly_exec(
            ["sh", "-c", _STAT_PATH_SNAPSHOT_COMMAND, "sh", path],
            operation="GNU stat namespace snapshot", max_output_bytes=512,
        )

    def run_mount_namespace_identity(self) -> EngineExecResult:
        """Read the mount namespace object identity through fixed GNU stat."""
        return self._run_fixed_readonly_exec(
            ["stat", "-Lc", "%d %i", "/proc/self/ns/mnt"],
            operation="mount namespace identity", max_output_bytes=128,
        )

    def run_mountinfo_snapshot(self) -> EngineExecResult:
        """Return namespace identity and mountinfo through one bounded exec."""
        return self._run_fixed_readonly_exec(["sh", "-c", _MOUNTINFO_SNAPSHOT_COMMAND], operation="mountinfo snapshot", max_output_bytes=_MAX_MOUNTINFO_OUTPUT_BYTES + 256)

    def run_mountinfo(self) -> EngineExecResult:
        """Read only this container process's mount namespace mountinfo.

        The argv is fixed internally (no shell, no caller-supplied command or
        path). Output is bounded and returned as bytes for strict UTF-8 parsing.
        """
        return self._run_fixed_readonly_exec(
            ["cat", "/proc/self/mountinfo"],
            operation="mountinfo",
            max_output_bytes=_MAX_MOUNTINFO_OUTPUT_BYTES,
        )

    def close(self) -> tuple[str, ...]:
        """Recheck peer and socket path, then close; return any trust drift."""
        if self.closed:
            return ()
        errors: list[str] = []
        try:
            snapshot = self.proc_reader(self.peer_pid)
            identity = _snapshot_identity(
                snapshot, self.peer_pid, self.peer_uid, self.peer_gid
            )
            if identity != self.peer_identity:
                errors.append("Engine peer process identity changed during session")
            if snapshot.pid_namespace_identity != self.peer_pid_namespace_identity:
                errors.append("Engine peer PID namespace identity changed during session")
        except Exception as exc:
            errors.append(f"cannot revalidate Engine peer ({type(exc).__name__})")
        if self.connection.sock is not self.raw_socket:
            errors.append("HTTP connection no longer references the verified Unix socket")
        try:
            after = _socket_metadata(self.lstat_fn, self.socket_path)
            if after != self.socket_metadata:
                errors.append("Engine socket path changed during session")
        except Exception as exc:
            errors.append(f"cannot revalidate Engine socket path ({type(exc).__name__})")
        self.closed = True
        try:
            self.connection.close()
        except OSError as exc:
            errors.append(f"cannot close Engine HTTP connection ({type(exc).__name__})")
        return tuple(errors)


def open_verified_engine_session(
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
    proc_root: str = "/proc",
) -> EngineSessionOpenResult:
    """Open and retain one verified socket after Engine/container inspection."""
    path = str(socket_path)
    if (
        not isinstance(socket_path, str)
        or not socket_path.startswith("/")
        or socket_path == "/"
        or os.path.normpath(socket_path) != socket_path
        or "\\" in socket_path
        or any(part in ("", ".", "..") for part in socket_path.split("/")[1:])
    ):
        return EngineSessionOpenResult(False, None, None,
                                       ("socket_path must be a normalized absolute non-root path",))
    if not isinstance(container_id, str) or not _CONTAINER_ID_RE.fullmatch(container_id):
        return EngineSessionOpenResult(False, None, None,
                                       ("container_id must be a full lowercase 64-character ID",))
    raw_socket = None
    connection = None
    try:
        if collector_euid_fn() != 0:
            raise ValueError("collector must run with effective UID 0")
        socket_before = _socket_metadata(lstat_fn, path)
        level = socket.SOL_SOCKET if peercred_level is None else peercred_level
        option = getattr(socket, "SO_PEERCRED", None) if peercred_option is None else peercred_option
        if option is None:
            raise ValueError("Linux SO_PEERCRED is unavailable")

        raw_socket = socket_factory(socket.AF_UNIX, socket.SOCK_STREAM)
        raw_socket.settimeout(3.0)
        raw_socket.connect(path)
        credentials = raw_socket.getsockopt(level, option, struct.calcsize("3i"))
        if not isinstance(credentials, (bytes, bytearray)) or len(credentials) != struct.calcsize("3i"):
            raise ValueError("SO_PEERCRED returned an invalid credential payload")
        peer_pid, peer_uid, peer_gid = struct.unpack("3i", credentials)
        if peer_pid <= 0 or peer_uid < 0 or peer_gid < 0:
            raise ValueError("SO_PEERCRED returned invalid peer credentials")
        collector_pid_namespace = probe_procfs_pid_namespace(proc_root)
        collector_pid_namespace_identity = (
            collector_pid_namespace.namespace_device,
            collector_pid_namespace.namespace_inode,
        )
        first = proc_reader(peer_pid)
        second = proc_reader(peer_pid)
        if first != second:
            raise ValueError("peer process identity changed during initial verification")
        peer_identity = _snapshot_identity(first, peer_pid, peer_uid, peer_gid)
        if first.pid_namespace_identity != collector_pid_namespace_identity:
            raise ValueError("Engine peer PID namespace differs from the collector PID namespace")

        connection = http_connection_factory("localhost", timeout=3.0)
        connection.sock = raw_socket
        version_data = _read_response(connection, "/version", json_response=True,
                                      max_bytes=_MAX_RESPONSE_BYTES)
        if not isinstance(version_data, dict):
            raise ValueError("Engine /version response must be a JSON object")
        api_version = version_data.get("ApiVersion")
        engine_version = version_data.get("Version")
        if not isinstance(api_version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+", api_version):
            raise ValueError("Engine /version ApiVersion is missing or malformed")
        if not isinstance(engine_version, str) or not engine_version.strip():
            raise ValueError("Engine /version Version is missing or malformed")
        prefix = f"/v{api_version}"
        info_data = _read_response(connection, prefix + "/info",
                                   json_response=True, max_bytes=_MAX_RESPONSE_BYTES)
        if not isinstance(info_data, dict):
            raise ValueError("Engine /info response must be a JSON object")
        engine_id = info_data.get("ID")
        if not isinstance(engine_id, str) or not engine_id.strip():
            raise ValueError("Engine /info ID is missing or malformed")
        container_data = _read_response(
            connection, prefix + "/containers/" + container_id + "/json",
            json_response=True, max_bytes=_MAX_RESPONSE_BYTES,
        )
        container_process_identity = _container_process_identity(
            container_data, container_id
        )
        mounts = container_process_identity.mounts
        engine_result = EngineAPIResult(
            True, path, peer_identity, engine_id, api_version, engine_version,
            container_id, mounts, (),
        )
        session = VerifiedEngineSession(
            socket_path=path, container_id=container_id,
            peer_pid=peer_pid, peer_uid=peer_uid, peer_gid=peer_gid,
            peer_identity=peer_identity, socket_metadata=socket_before,
            connection=connection, raw_socket=raw_socket,
            proc_reader=proc_reader, lstat_fn=lstat_fn,
            engine_result=engine_result,
            peer_pid_namespace_identity=collector_pid_namespace_identity,
            container_process_identity=container_process_identity,
            proc_root=proc_root,
        )
        return EngineSessionOpenResult(True, session, engine_result, ())
    except (OSError, ValueError, TypeError, struct.error, http.client.HTTPException) as exc:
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
        return EngineSessionOpenResult(
            False, None, None,
            (f"verified Engine session failed closed ({type(exc).__name__}): {exc}",),
        )
    except Exception as exc:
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
        return EngineSessionOpenResult(
            False, None, None,
            (f"verified Engine session failed closed ({type(exc).__name__})",),
        )
