#!/usr/bin/env python3
"""Tests for a persistent verified Engine session and constrained stat exec."""
from __future__ import annotations

import json
import os
import socket
import stat
import struct
import unittest
from types import SimpleNamespace

import _loader  # noqa: F401
from nginx_linux_engine_peer import ProcessSnapshot
from nginx_linux_engine_session import (
    _decode_multiplexed_stream,
    open_verified_engine_session,
)

CONTAINER_ID = "a" * 64
EXEC_ID = "b" * 64
SOCKET_PATH = "/var/run/docker.sock"
_PID_NS = os.stat("/proc/self/ns/pid")
_PID_NS_ID = (_PID_NS.st_dev, _PID_NS.st_ino)


class FakeResponse:
    def __init__(self, body, *, status=200, headers=None, will_close=False):
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.status = status
        self.headers = headers or {"Content-Length": str(len(self.body))}
        self.will_close = will_close

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read(self, amount=-1):
        if amount < 0:
            result, self.body = self.body, b""
            return result
        result, self.body = self.body[:amount], self.body[amount:]
        return result


class FakeSocket:
    def __init__(self, credentials):
        self.credentials = credentials
        self.connected_path = None
        self.closed = False

    def settimeout(self, value):
        pass

    def connect(self, path):
        self.connected_path = path

    def getsockopt(self, level, option, size):
        return self.credentials

    def close(self):
        self.closed = True


class FakeHTTPConnection:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.sock = None
        self.closed = False

    def request(self, method, path, body=None, headers=None):
        self.requests.append((method, path, body, headers))

    def getresponse(self):
        return self.responses.pop(0)

    def close(self):
        self.closed = True
        if self.sock is not None:
            self.sock.close()


def _frame(stream_type, payload):
    return bytes([stream_type, 0, 0, 0]) + struct.pack(">I", len(payload)) + payload


def _open_responses(inspect_data=None):
    if inspect_data is None:
        inspect_data = {"Id": CONTAINER_ID, "State": {"Running": True, "Pid": 9876},
                        "Mounts": [{"Type": "bind", "Source": "/opt/nginx",
                                    "Destination": "/etc/nginx", "RW": False}]}
    return [
        FakeResponse({"ApiVersion": "1.47", "Version": "28.0.1"}),
        FakeResponse({"ID": "engine-123"}),
        FakeResponse(inspect_data),
    ]


def _exec_responses(stdout=b"", *, stderr=b"", exit_code=0, exec_id=EXEC_ID,
                    running=False, create_status=200, start_status=200):
    stream = _frame(1, stdout) + (_frame(2, stderr) if stderr else b"")
    return [
        FakeResponse({"Id": exec_id}, status=create_status),
        FakeResponse(stream, status=start_status,
                     headers={"Content-Length": str(len(stream)),
                              "Content-Type": "application/vnd.docker.raw-stream"}),
        FakeResponse({"Running": running, "ExitCode": exit_code}),
    ]


def _run(*, extra_responses=(), snapshots=None, path_stats=None, collector_uid=0, inspect_data=None):
    peer = ProcessSnapshot(4321, 123456, 0, 0, "/usr/bin/dockerd",
                           "dockerd", "/usr/bin/dockerd",
                           "0::/system.slice/docker.service", _PID_NS_ID)
    reads = iter(snapshots if snapshots is not None else (peer, peer, peer))
    before = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660, st_uid=0,
                             st_dev=8, st_ino=99)
    stats = iter(path_stats if path_stats is not None else (before, before))
    fake_socket = FakeSocket(struct.pack("3i", peer.pid, 0, 0))
    fake_connection = FakeHTTPConnection(_open_responses(inspect_data) + list(extra_responses))
    opened = open_verified_engine_session(
        SOCKET_PATH, CONTAINER_ID,
        socket_factory=lambda *_args: fake_socket,
        proc_reader=lambda _pid: next(reads),
        lstat_fn=lambda _path: next(stats),
        collector_euid_fn=lambda: collector_uid,
        peercred_level=socket.SOL_SOCKET,
        peercred_option=1,
        http_connection_factory=lambda *_args, **_kwargs: fake_connection,
    )
    return opened, fake_socket, fake_connection


class TestDockerMultiplexDecoder(unittest.TestCase):
    def test_decodes_stdout_and_stderr_frames(self):
        stdout, stderr = _decode_multiplexed_stream(
            _frame(1, b"out") + _frame(2, b"err")
        )
        self.assertEqual(stdout, b"out")
        self.assertEqual(stderr, b"err")

    def test_rejects_truncated_header(self):
        with self.assertRaises(ValueError):
            _decode_multiplexed_stream(b"\x01\x00")

    def test_rejects_nonzero_reserved_bytes(self):
        with self.assertRaises(ValueError):
            _decode_multiplexed_stream(b"\x01\x01\x00\x00\x00\x00\x00\x00")

    def test_rejects_unknown_stream_type(self):
        with self.assertRaises(ValueError):
            _decode_multiplexed_stream(_frame(3, b"x"))


class TestVerifiedEngineSession(unittest.TestCase):
    def test_opens_session_and_runs_stat_only_over_same_connection(self):
        extra = _exec_responses(stdout=b"stat (GNU coreutils) 9.4\n")
        extra += _exec_responses(stdout=b"81a4 0 0 8 123\n")
        opened, fake_socket, connection = _run(extra_responses=extra)
        self.assertTrue(opened.valid, opened.diagnostics)
        session = opened.session
        self.assertIsNotNone(session)
        self.assertIs(connection.sock, fake_socket)
        version = session.run_stat_version()
        self.assertTrue(version.valid, version.diagnostics)
        self.assertIn(b"GNU coreutils", version.stdout)
        metadata = session.run_stat_path("/etc/nginx/stream.d/managed.conf")
        self.assertTrue(metadata.valid, metadata.diagnostics)
        self.assertEqual(metadata.stdout, b"81a4 0 0 8 123\n")
        self.assertEqual(len(connection.requests), 9)
        self.assertEqual(connection.requests[3][0:2], (
            "POST", "/v1.47/containers/" + CONTAINER_ID + "/exec"
        ))
        self.assertEqual(json.loads(connection.requests[3][2])["Cmd"], ["stat", "--version"])
        self.assertEqual(json.loads(connection.requests[6][2])["Cmd"],
                         ["stat", "-c", "%f %u %g %d %i", "--", "/etc/nginx/stream.d/managed.conf"])
        self.assertEqual(session.close(), ())
        self.assertTrue(connection.closed)

    def test_initial_inspect_pins_exact_container_process_identity(self):
        opened, _, _ = _run()
        self.assertTrue(opened.valid, opened.diagnostics)
        self.assertEqual(opened.session.container_process_identity.container_id, CONTAINER_ID)
        self.assertIs(opened.session.container_process_identity.running, True)
        self.assertEqual(opened.session.container_process_identity.pid, 9876)
        self.assertEqual(len(opened.session.container_process_identity.mounts), 1)
        self.assertEqual(opened.session.close(), ())

    def test_initial_inspect_rejects_invalid_process_state_fields(self):
        base_mounts = [{"Type": "bind", "Source": "/opt/nginx", "Destination": "/etc/nginx", "RW": False}]
        invalid_states = [
            {"Running": False, "Pid": 9876}, {"Running": 1, "Pid": 9876},
            {"Running": True, "Pid": True}, {"Running": True, "Pid": 0},
            {"Running": True, "Pid": -1}, {"Running": True, "Pid": 1.5},
            {"Running": True, "Pid": "9876"}, {"Running": True, "Pid": None},
            {"Running": True},
        ]
        for state in invalid_states:
            with self.subTest(state=state):
                opened, fake_socket, connection = _run(
                    inspect_data={"Id": CONTAINER_ID, "State": state, "Mounts": base_mounts}
                )
                self.assertFalse(opened.valid)
                self.assertIsNone(opened.session)
                self.assertTrue(fake_socket.closed)
                self.assertEqual(len(connection.requests), 3)

    def test_initial_inspect_rejects_missing_state_or_wrong_id(self):
        cases = [
            {"Id": CONTAINER_ID, "Mounts": []},
            {"Id": "b" * 64, "State": {"Running": True, "Pid": 9876}, "Mounts": []},
            {"Id": CONTAINER_ID, "State": [], "Mounts": []},
        ]
        for data in cases:
            with self.subTest(data=data):
                opened, _, _ = _run(inspect_data=data)
                self.assertFalse(opened.valid)
                self.assertIsNone(opened.session)

    def test_same_session_reinspection_accepts_unchanged_process_and_mounts(self):
        mounts = [{"Type": "bind", "Source": "/opt/nginx", "Destination": "/etc/nginx", "RW": False}]
        extra = [FakeResponse({"Id": CONTAINER_ID, "State": {"Running": True, "Pid": 9876}, "Mounts": mounts})]
        opened, _, connection = _run(extra_responses=extra)
        self.assertTrue(opened.valid, opened.diagnostics)
        result = opened.session.reinspect_container_process()
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(result.identity.pid, 9876)
        self.assertEqual(connection.requests[3][0:2], ("GET", "/v1.47/containers/" + CONTAINER_ID + "/json"))
        self.assertEqual(opened.session.close(), ())

    def test_same_session_reinspection_rejects_pid_running_id_and_mount_drift(self):
        base_mounts = [{"Type": "bind", "Source": "/opt/nginx", "Destination": "/etc/nginx", "RW": False}]
        changed_mounts = [{"Type": "bind", "Source": "/opt/other", "Destination": "/etc/nginx", "RW": False}]
        changed = [
            {"Id": CONTAINER_ID, "State": {"Running": True, "Pid": 9999}, "Mounts": base_mounts},
            {"Id": CONTAINER_ID, "State": {"Running": False, "Pid": 9876}, "Mounts": base_mounts},
            {"Id": CONTAINER_ID, "State": {"Running": True, "Pid": 9876}, "Mounts": changed_mounts},
            {"Id": "b" * 64, "State": {"Running": True, "Pid": 9876}, "Mounts": base_mounts},
        ]
        for data in changed:
            with self.subTest(data=data):
                opened, _, _ = _run(extra_responses=[FakeResponse(data)])
                self.assertTrue(opened.valid, opened.diagnostics)
                result = opened.session.reinspect_container_process()
                self.assertFalse(result.valid)
                self.assertIsNone(result.identity)
                self.assertTrue(any("failed closed" in item for item in result.diagnostics))
                opened.session.close()

    def test_same_session_reinspection_rejects_malformed_pid(self):
        extra = [FakeResponse({"Id": CONTAINER_ID, "State": {"Running": True, "Pid": True}, "Mounts": []})]
        opened, _, _ = _run(extra_responses=extra)
        self.assertTrue(opened.valid, opened.diagnostics)
        result = opened.session.reinspect_container_process()
        self.assertFalse(result.valid)
        self.assertTrue(any("positive integer" in item for item in result.diagnostics))
        opened.session.close()

    def test_rejects_arbitrary_or_invalid_stat_path(self):
        opened, _, connection = _run()
        self.assertTrue(opened.valid, opened.diagnostics)
        result = opened.session.run_stat_path("/etc/../shadow")
        self.assertFalse(result.valid)
        self.assertEqual(len(connection.requests), 3)
        opened.session.close()

    def test_rejects_invalid_exec_id(self):
        opened, _, connection = _run(extra_responses=_exec_responses(
            stdout=b"x", exec_id="short"
        ))
        self.assertTrue(opened.valid, opened.diagnostics)
        result = opened.session.run_stat_version()
        self.assertFalse(result.valid)
        self.assertTrue(any("invalid exec ID" in item for item in result.diagnostics))
        opened.session.close()

    def test_rejects_nonzero_exit_code(self):
        opened, _, _ = _run(extra_responses=_exec_responses(
            stderr=b"stat: denied", exit_code=1
        ))
        self.assertTrue(opened.valid, opened.diagnostics)
        result = opened.session.run_stat_version()
        self.assertFalse(result.valid)
        self.assertEqual(result.exit_code, 1)
        opened.session.close()

    def test_rejects_stderr_on_success(self):
        opened, _, _ = _run(extra_responses=_exec_responses(
            stdout=b"ok", stderr=b"warning", exit_code=0
        ))
        self.assertTrue(opened.valid, opened.diagnostics)
        result = opened.session.run_stat_version()
        self.assertFalse(result.valid)
        self.assertTrue(any("stderr" in item for item in result.diagnostics))
        opened.session.close()

    def test_rejects_exec_still_running(self):
        opened, _, _ = _run(extra_responses=_exec_responses(
            stdout=b"ok", running=True
        ))
        self.assertTrue(opened.valid, opened.diagnostics)
        result = opened.session.run_stat_version()
        self.assertFalse(result.valid)
        self.assertTrue(any("still running" in item for item in result.diagnostics))
        opened.session.close()


    def test_rejects_engine_peer_in_different_pid_namespace(self):
        peer = ProcessSnapshot(4321, 123456, 0, 0, "/usr/bin/dockerd",
                               "dockerd", "/usr/bin/dockerd",
                               "0::/system.slice/docker.service", (8, 99999))
        opened, _, connection = _run(snapshots=(peer, peer))
        self.assertFalse(opened.valid)
        self.assertIsNone(opened.session)
        self.assertTrue(any("PID namespace differs" in item for item in opened.diagnostics))
        self.assertEqual(connection.requests, [])

    def test_rejects_peer_pid_namespace_drift_on_close(self):
        peer = ProcessSnapshot(4321, 123456, 0, 0, "/usr/bin/dockerd",
                               "dockerd", "/usr/bin/dockerd",
                               "0::/system.slice/docker.service", _PID_NS_ID)
        changed = ProcessSnapshot(4321, 123456, 0, 0, "/usr/bin/dockerd",
                                  "dockerd", "/usr/bin/dockerd",
                                  "0::/system.slice/docker.service", (8, 99999))
        opened, _, _ = _run(snapshots=(peer, peer, changed))
        self.assertTrue(opened.valid, opened.diagnostics)
        errors = opened.session.close()
        self.assertTrue(any("PID namespace identity changed" in item for item in errors))

    def test_rejects_peer_identity_drift_on_close(self):
        peer = ProcessSnapshot(4321, 123456, 0, 0, "/usr/bin/dockerd",
                               "dockerd", "/usr/bin/dockerd",
                               "0::/system.slice/docker.service", _PID_NS_ID)
        changed = ProcessSnapshot(4321, 999999, 0, 0, "/usr/bin/dockerd",
                                  "dockerd", "/usr/bin/dockerd",
                                  "0::/system.slice/docker.service", _PID_NS_ID)
        opened, _, _ = _run(snapshots=(peer, peer, changed))
        self.assertTrue(opened.valid, opened.diagnostics)
        errors = opened.session.close()
        self.assertTrue(any("identity changed" in item for item in errors))

    def test_rejects_http_connection_socket_replacement_on_close(self):
        opened, _, connection = _run()
        self.assertTrue(opened.valid, opened.diagnostics)
        connection.sock = FakeSocket(struct.pack("3i", 4321, 0, 0))
        errors = opened.session.close()
        self.assertTrue(any("no longer references" in item for item in errors))

    def test_rejects_socket_replacement_on_close(self):
        before = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660, st_uid=0,
                                 st_dev=8, st_ino=99)
        after = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660, st_uid=0,
                                st_dev=8, st_ino=100)
        opened, _, _ = _run(path_stats=(before, after))
        self.assertTrue(opened.valid, opened.diagnostics)
        errors = opened.session.close()
        self.assertTrue(any("socket path changed" in item for item in errors))

    def test_rejects_non_root_collector(self):
        opened, fake_socket, _ = _run(collector_uid=1000)
        self.assertFalse(opened.valid)
        self.assertIsNone(opened.session)
        self.assertIsNone(fake_socket.connected_path)


    def test_reads_combined_mountinfo_snapshot_with_fixed_command(self):
        payload = b"SMNS1 8 4026531840\n1 0 8:1 / / rw - ext4 /dev/vda1 rw\n\nSMNS1-END 8 4026531840\n"
        opened, _, connection = _run(extra_responses=_exec_responses(stdout=payload))
        self.assertTrue(opened.valid, opened.diagnostics)
        result = opened.session.run_mountinfo_snapshot()
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(result.stdout, payload)
        command = json.loads(connection.requests[3][2])["Cmd"]
        self.assertEqual(command[:2], ["sh", "-c"])
        self.assertIn("/proc/$$/ns/mnt", command[2])
        self.assertIn("/proc/$$/mountinfo", command[2])
        self.assertIn("SMNS1-END", command[2])
        opened.session.close()

    def test_reads_stat_path_snapshot_with_fixed_command(self):
        payload = b"SMST2 8 4026531840 41\n81a4 0 0 8 123\nSMST2-END 8 4026531840\n"
        opened, _, connection = _run(extra_responses=_exec_responses(stdout=payload))
        self.assertTrue(opened.valid, opened.diagnostics)
        result = opened.session.run_stat_path_snapshot("/etc/nginx/stream.conf")
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(result.stdout, payload)
        command = json.loads(connection.requests[3][2])["Cmd"]
        self.assertEqual(command[:2], ["sh", "-c"])
        self.assertEqual(command[-1], "/etc/nginx/stream.conf")
        self.assertIn("/proc/self/ns/mnt", command[2])
        self.assertIn("/proc/self/fdinfo/3", command[2])
        self.assertIn("mnt_id:", command[2])
        opened.session.close()

    def test_stat_path_snapshot_accepts_root_component(self):
        payload = b"SMST2 8 4026531840 1\n41ed 0 0 8 2\nSMST2-END 8 4026531840\n"
        opened, _, connection = _run(extra_responses=_exec_responses(stdout=payload))
        self.assertTrue(opened.valid, opened.diagnostics)
        result = opened.session.run_stat_path_snapshot("/")
        self.assertTrue(result.valid, result.diagnostics)
        command = json.loads(connection.requests[3][2])["Cmd"]
        self.assertEqual(command[-1], "/")
        opened.session.close()

    def test_stat_path_snapshot_rejects_non_normalized_paths(self):
        opened, _, connection = _run()
        result = opened.session.run_stat_path_snapshot("/etc/../etc/passwd")
        self.assertFalse(result.valid)
        self.assertFalse(any(request[1] == "POST" for request in connection.requests))
        opened.session.close()

    def test_reads_mount_namespace_identity_with_fixed_read_only_command(self):
        opened, _, connection = _run(extra_responses=_exec_responses(stdout=b"8 4026531840\n"))
        self.assertTrue(opened.valid, opened.diagnostics)
        result = opened.session.run_mount_namespace_identity()
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(json.loads(connection.requests[3][2])["Cmd"], ["stat", "-Lc", "%d %i", "/proc/self/ns/mnt"])
        opened.session.close()

    def test_reads_mountinfo_with_fixed_read_only_command(self):
        mountinfo = b"1 0 8:1 / / rw - ext4 /dev/sda1 rw\n"
        opened, _, connection = _run(extra_responses=_exec_responses(stdout=mountinfo))
        self.assertTrue(opened.valid, opened.diagnostics)
        result = opened.session.run_mountinfo()
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(result.stdout, mountinfo)
        self.assertEqual(json.loads(connection.requests[3][2])["Cmd"],
                         ["cat", "/proc/self/mountinfo"])
        opened.session.close()

    def test_mountinfo_output_is_bounded(self):
        oversized = b"x" * (256 * 1024 + 1)
        opened, _, _ = _run(extra_responses=_exec_responses(stdout=oversized))
        self.assertTrue(opened.valid, opened.diagnostics)
        result = opened.session.run_mountinfo()
        self.assertFalse(result.valid)
        self.assertTrue(any("exceeds limit" in item for item in result.diagnostics))
        opened.session.close()

if __name__ == "__main__":
    unittest.main()
