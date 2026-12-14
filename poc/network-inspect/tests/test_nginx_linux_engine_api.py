#!/usr/bin/env python3
"""Mocked tests for the direct Docker Engine API adapter."""
from __future__ import annotations

import io
import json
import socket
import stat
import struct
import unittest
from types import SimpleNamespace

import _loader  # noqa: F401
from nginx_linux_engine_peer import ProcessSnapshot
from nginx_linux_engine_api import inspect_container_over_verified_socket


CONTAINER_ID = "a" * 64
SOCKET_PATH = "/var/run/docker.sock"


class _PersistentBytesIO(io.BytesIO):
    def close(self):
        # HTTPResponse closes its makefile; keep the shared response stream
        # alive so sequential keep-alive responses can be parsed in order.
        pass


class FakeSocket:
    def __init__(self, credentials, response_bytes):
        self.credentials = credentials
        self.connected_path = None
        self.closed = False
        self.timeout = None
        self.sent = []
        self.response_stream = _PersistentBytesIO(response_bytes)

    def settimeout(self, value):
        self.timeout = value

    def connect(self, path):
        self.connected_path = path

    def getsockopt(self, level, option, size):
        return self.credentials

    def sendall(self, data):
        self.sent.append(data)

    def makefile(self, mode, buffering=None):
        return self.response_stream

    def close(self):
        self.closed = True


class FakeHTTPConnection:
    def __init__(self, host, timeout):
        self.host = host
        self.timeout = timeout
        self.sock = None

    def request(self, method, path, headers):
        assert self.sock is not None
        self.sock.sendall((method + " " + path + " HTTP/1.1\r\n").encode())
        for key, value in headers.items():
            self.sock.sendall((key + ": " + value + "\r\n").encode())
        self.sock.sendall(b"\r\n")

    def getresponse(self):
        import http.client
        response = http.client.HTTPResponse(self.sock)
        response.begin()
        return response

    def close(self):
        if self.sock is not None:
            self.sock.close()


def _snapshot(pid=4321, uid=0, gid=0, executable="/usr/bin/dockerd",
              comm="dockerd", argv0="/usr/bin/dockerd", start=123456):
    return ProcessSnapshot(pid, start, uid, gid, executable, comm, argv0,
                           "0::/system.slice/docker.service")


def _http_response(body, *, status=200, connection="keep-alive"):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return (
        f"HTTP/1.1 {status} {'OK' if status == 200 else 'ERROR'}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(raw)}\r\n"
        f"Connection: {connection}\r\n\r\n"
    ).encode() + raw


def _responses(*, version=None, info=None, container=None, status=200,
               connection="keep-alive"):
    version = version if version is not None else {
        "ApiVersion": "1.47", "Version": "28.0.1"
    }
    info = info if info is not None else {"ID": "engine-identity-123"}
    container = container if container is not None else {
        "Id": CONTAINER_ID,
        "Mounts": [{
            "Type": "bind", "Source": "/opt/managed",
            "Destination": "/etc/nginx/stream.d", "RW": False,
        }],
    }
    return b"".join((
        _http_response(version, status=status, connection=connection),
        _http_response(info),
        _http_response(container),
    ))


def _run(*, responses=None, snapshots=None, credentials=None,
         path_stats=None, collector_uid=0, container_id=CONTAINER_ID):
    peer = _snapshot()
    raw_credentials = credentials or struct.pack("3i", peer.pid, peer.effective_uid, peer.effective_gid)
    fake_socket = FakeSocket(raw_credentials, responses if responses is not None else _responses())
    reads = iter(snapshots if snapshots is not None else (peer, peer, peer))
    default_stat = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660, st_uid=0,
                                   st_dev=8, st_ino=99)
    stats = iter(path_stats if path_stats is not None else (default_stat, default_stat))
    result = inspect_container_over_verified_socket(
        SOCKET_PATH, container_id,
        socket_factory=lambda *_args: fake_socket,
        proc_reader=lambda _pid: next(reads),
        lstat_fn=lambda _path: next(stats),
        collector_euid_fn=lambda: collector_uid,
        peercred_level=socket.SOL_SOCKET,
        peercred_option=1,
        http_connection_factory=FakeHTTPConnection,
    )
    return result, fake_socket


class TestDirectEngineAPIAdapter(unittest.TestCase):
    def test_reads_engine_and_container_metadata_on_one_verified_socket(self):
        result, fake = _run()
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(result.engine_id, "engine-identity-123")
        self.assertEqual(result.api_version, "1.47")
        self.assertEqual(result.engine_version, "28.0.1")
        self.assertEqual(result.container_id, CONTAINER_ID)
        self.assertEqual(len(result.mounts), 1)
        self.assertEqual(result.mounts[0].source, "/opt/managed")
        self.assertEqual(result.mounts[0].destination, "/etc/nginx/stream.d")
        self.assertEqual(fake.connected_path, SOCKET_PATH)
        self.assertEqual(len(fake.sent), 15)
        self.assertTrue(fake.closed)

    def test_requests_are_version_negotiated_and_use_same_connection(self):
        result, fake = _run()
        sent = b"".join(fake.sent).decode()
        self.assertIn("GET /version HTTP/1.1", sent)
        self.assertIn("GET /v1.47/info HTTP/1.1", sent)
        self.assertIn("GET /v1.47/containers/" + CONTAINER_ID + "/json HTTP/1.1", sent)
        self.assertEqual(sent.count("Connection: keep-alive"), 3)
        self.assertTrue(result.valid)

    def test_rejects_short_or_noncanonical_container_id_before_connect(self):
        result, fake = _run(container_id="a" * 12)
        self.assertFalse(result.valid)
        self.assertIsNone(fake.connected_path)
        self.assertTrue(any("full lowercase 64-character" in item for item in result.diagnostics))

    def test_rejects_non_root_collector(self):
        result, fake = _run(collector_uid=1000)
        self.assertFalse(result.valid)
        self.assertIsNone(fake.connected_path)

    def test_rejects_peer_process_identity_drift_after_api(self):
        peer = _snapshot()
        result, _ = _run(snapshots=(peer, peer, _snapshot(start=999)))
        self.assertFalse(result.valid)
        self.assertTrue(any("changed during API transaction" in item for item in result.diagnostics))

    def test_rejects_socket_path_replacement_after_api(self):
        before = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660, st_uid=0, st_dev=8, st_ino=99)
        after = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660, st_uid=0, st_dev=8, st_ino=100)
        result, _ = _run(path_stats=(before, after))
        self.assertFalse(result.valid)
        self.assertTrue(any("socket path changed" in item for item in result.diagnostics))

    def test_rejects_wrong_container_id_returned_by_engine(self):
        body = {"Id": "b" * 64, "Mounts": []}
        result, _ = _run(responses=_responses(container=body))
        self.assertFalse(result.valid)
        self.assertTrue(any("different container ID" in item for item in result.diagnostics))

    def test_rejects_missing_engine_id(self):
        result, _ = _run(responses=_responses(info={"ID": ""}))
        self.assertFalse(result.valid)
        self.assertTrue(any("Engine /info ID" in item for item in result.diagnostics))

    def test_rejects_malformed_api_version(self):
        result, _ = _run(responses=_responses(version={"ApiVersion": "latest", "Version": "x"}))
        self.assertFalse(result.valid)
        self.assertTrue(any("ApiVersion" in item for item in result.diagnostics))

    def test_rejects_non_keepalive_response(self):
        result, _ = _run(responses=_responses(connection="close"))
        self.assertFalse(result.valid)
        self.assertTrue(any("did not keep the verified socket alive" in item for item in result.diagnostics))

    def test_rejects_http_error(self):
        result, _ = _run(responses=_responses(status=403))
        self.assertFalse(result.valid)
        self.assertTrue(any("HTTP 403" in item for item in result.diagnostics))

    def test_rejects_malformed_json(self):
        raw = _http_response(b"{bad")
        result, _ = _run(responses=raw + _http_response({"ID": "x"}) + _http_response({"Id": CONTAINER_ID, "Mounts": []}))
        self.assertFalse(result.valid)
        self.assertTrue(any("invalid JSON" in item for item in result.diagnostics))

    def test_rejects_oversized_content_length(self):
        raw = b"HTTP/1.1 200 OK\r\nContent-Length: 999999999\r\nConnection: keep-alive\r\n\r\n"
        result, _ = _run(responses=raw)
        self.assertFalse(result.valid)
        self.assertTrue(any("exceeds size limit" in item for item in result.diagnostics))

    def test_rejects_invalid_mount_records(self):
        bad = {"Id": CONTAINER_ID, "Mounts": [{"Type": "bind", "Source": "relative",
                "Destination": "/etc/nginx", "RW": False}]}
        result, _ = _run(responses=_responses(container=bad))
        self.assertFalse(result.valid)
        self.assertTrue(any("Source" in item for item in result.diagnostics))

    def test_rejects_non_boolean_mount_rw(self):
        bad = {"Id": CONTAINER_ID, "Mounts": [{"Type": "bind", "Source": "/opt",
                "Destination": "/etc", "RW": "false"}]}
        result, _ = _run(responses=_responses(container=bad))
        self.assertFalse(result.valid)
        self.assertTrue(any(".RW must be boolean" in item for item in result.diagnostics))

    def test_rejects_mounts_not_array(self):
        bad = {"Id": CONTAINER_ID, "Mounts": None}
        result, _ = _run(responses=_responses(container=bad))
        self.assertFalse(result.valid)
        self.assertTrue(any("Mounts must be an array" in item for item in result.diagnostics))

    def test_rejects_unframed_keepalive_response(self):
        raw = b"HTTP/1.1 200 OK\\r\\nConnection: keep-alive\\r\\n\\r\\n"
        result, _ = _run(responses=raw)
        self.assertFalse(result.valid)
        self.assertTrue(any("no bounded HTTP body framing" in item for item in result.diagnostics))

    def test_rejects_root_mount_source(self):
        bad = {"Id": CONTAINER_ID, "Mounts": [{"Type": "bind", "Source": "/",
                "Destination": "/etc/nginx", "RW": False}]}
        result, _ = _run(responses=_responses(container=bad))
        self.assertFalse(result.valid)
        self.assertTrue(any("Source" in item for item in result.diagnostics))


if __name__ == "__main__":
    unittest.main()
