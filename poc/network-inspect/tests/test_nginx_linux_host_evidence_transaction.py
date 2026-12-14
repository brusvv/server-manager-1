#!/usr/bin/env python3
"""Tests for the bounded local host/container evidence transaction."""
from __future__ import annotations

import unittest

import _loader  # noqa: F401
from nginx_filesystem_inspector import inspect_path_evidence
from nginx_filesystem_collector import FilesystemCollectionResult
from nginx_host_evidence import EnginePeerIdentity, MountNamespaceIdentity
from nginx_linux_engine_api import EngineAPIResult, EngineMount
from nginx_linux_engine_session import EngineExecResult, EngineSessionOpenResult
from nginx_linux_host_evidence_transaction import collect_local_host_evidence_transaction, _parse_container_mountinfo_snapshot
from nginx_linux_mountinfo_collector import HostMountInfoSnapshot

CONTAINER_ID = "a" * 64
RUNTIME_PATH = "/etc/nginx/stream.d/managed.conf"
HOST_PATH = "/opt/nginx/stream.d/managed.conf"


def _stat(mode, inode):
    return EngineExecResult(True, 0,
                            f"{mode:x} 0 0 8 {inode}\n".encode(), b"", ())


def _container_walk(inode_base=0):
    return [
        _stat(0o040755, inode_base + 1),
        _stat(0o040755, inode_base + 2),
        _stat(0o040755, inode_base + 3),
        _stat(0o040755, inode_base + 4),
        _stat(0o100644, inode_base + 5),
    ]


def _inspection(path, inode_base=0):
    parts = path.strip("/").split("/")
    chain = ("/",) + tuple("/" + "/".join(parts[:i]) for i in range(1, len(parts) + 1))
    observations = []
    for index, component in enumerate(chain):
        directory = index < len(chain) - 1
        observations.append({
            "path": component,
            "kind": "directory" if directory else "regular",
            "mode": 0o755 if directory else 0o644,
            "uid": 0, "gid": 0, "device": 8, "inode": inode_base + index + 1,
            "is_symlink": False,
        })
    return inspect_path_evidence(path, observations)


class FakeSession:
    def __init__(self, *, close_diagnostics=(), path_results=None):
        self.container_id = CONTAINER_ID
        self.engine_result = EngineAPIResult(
            True, "/var/run/docker.sock",
            EnginePeerIdentity(4321, 123456, 0, 0, "/usr/bin/dockerd"),
            "engine-123", "1.47", "28.0.1", CONTAINER_ID,
            (EngineMount("bind", "/opt/nginx", "/etc/nginx", False),), (),
        )
        self.path_results = list(path_results if path_results is not None else _container_walk() + _container_walk() + _container_walk() + _container_walk())
        self.close_diagnostics = close_diagnostics
        self.closed = False
        self.stat_paths = []
        self.namespace_results = [b"8 4026531840\n"] * 4
        self.walk_namespace_results = [(8, 4026531840)] * 20
        self.mountinfo_results = ["1 0 8:1 / / rw - ext4 /dev/vda1 rw\n41 1 8:1 / /etc/nginx rw - ext4 /dev/vda1 rw\n"] * 4

    def run_stat_version(self):
        return EngineExecResult(True, 0, b"stat (GNU coreutils) 9.4\n", b"", ())

    def run_stat_path(self, path):
        self.stat_paths.append(path)
        if not self.path_results:
            return EngineExecResult(False, 1, b"", b"", ("fixture exhausted",))
        return self.path_results.pop(0)

    def run_stat_path_snapshot(self, path):
        result = self.run_stat_path(path)
        device, inode = self.walk_namespace_results.pop(0)
        if not result.valid:
            return result
        mount_id = 41 if path == "/etc/nginx" or path.startswith("/etc/nginx/") else 1
        output = f"SMST2 {device} {inode} {mount_id}\n".encode() + result.stdout + f"SMST2-END {device} {inode}\n".encode()
        return EngineExecResult(True, 0, output, b"", ())

    def run_mountinfo_snapshot(self):
        identity = self.namespace_results.pop(0).decode().strip()
        mountinfo = self.mountinfo_results.pop(0)
        output = f"SMNS1 {identity}\n" + mountinfo + f"\nSMNS1-END {identity}\n"
        return EngineExecResult(True, 0, output.encode(), b"", ())

    def run_mount_namespace_identity(self):
        return EngineExecResult(True, 0, self.namespace_results.pop(0), b"", ())

    def run_mountinfo(self):
        if not self.mountinfo_results:
            return EngineExecResult(False, 1, b"", b"", ("mountinfo fixture exhausted",))
        return EngineExecResult(True, 0, self.mountinfo_results.pop(0).encode("utf-8"), b"", ())

    def close(self):
        self.closed = True
        return self.close_diagnostics


def _run(*, session=None, open_valid=True, host_result=None, host_results=None, host_exception=False,
         host_mountinfos=None, container_mountinfos=None, host_namespace_samples=None,
         expected_host_path=HOST_PATH, expected_host_id="local-host",
         container_id=CONTAINER_ID):
    session = session or FakeSession()
    if container_mountinfos is not None:
        values = list(container_mountinfos)
        session.mountinfo_results = [values[0], values[0], values[1], values[1]] if len(values) == 2 else values
    opener_calls = []
    host_calls = []
    host_mountinfo_calls = []
    namespace_calls = []
    def opener(socket_path, requested_container_id, **kwargs):
        opener_calls.append((socket_path, requested_container_id))
        return EngineSessionOpenResult(
            open_valid, session if open_valid else None,
            session.engine_result if open_valid else None,
            () if open_valid else ("SO_PEERCRED blocked",),
        )
    def host_collector(path, **kwargs):
        host_calls.append(path)
        if host_exception:
            raise OSError("host path unavailable")
        if host_results is not None:
            return host_results[len(host_calls) - 1]
        return host_result if host_result is not None else FilesystemCollectionResult(
            True, _inspection(path), (), (1, 1, 36, 36, 36)
        )
    def host_mount_namespace_reader():
        return MountNamespaceIdentity(8, 4026531840)
    def host_mountinfo_snapshot_reader():
        index = len(namespace_calls)
        namespace_calls.append(index)
        values = host_namespace_samples or [MountNamespaceIdentity(8, 4026531840)] * 2
        payload = "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n36 1 8:1 / /opt/nginx rw - ext4 /dev/vda1 rw\n" if host_mountinfos is None else (host_mountinfos[index // 2] if len(host_mountinfos) == 2 else host_mountinfos[index])
        host_mountinfo_calls.append(payload)
        identity = values[index // 2] if len(values) == 2 else values[index]
        return HostMountInfoSnapshot(identity.device, identity.inode, payload)
    result = collect_local_host_evidence_transaction(
        socket_path="/var/run/docker.sock",
        container_id=container_id,
        expected_host_id=expected_host_id,
        expected_host_path=expected_host_path,
        expected_runtime_path=RUNTIME_PATH,
        session_opener=opener,
        host_collector=host_collector,
        host_mountinfo_snapshot_reader=host_mountinfo_snapshot_reader,
        host_namespace_reader=host_mount_namespace_reader,
    )
    return result, session, opener_calls, host_calls


class TestLocalHostEvidenceTransaction(unittest.TestCase):
    def test_container_snapshot_parser_rejects_namespace_identity_drift(self):
        payload = b"SMNS1 8 4026531840\n1 0 8:1 / / rw - ext4 /dev/vda1 rw\n\nSMNS1-END 8 4026531841\n"
        with self.assertRaisesRegex(ValueError, "namespace identity changed"):
            _parse_container_mountinfo_snapshot(payload)

    def test_container_snapshot_parser_rejects_bad_framing(self):
        with self.assertRaisesRegex(ValueError, "framing"):
            _parse_container_mountinfo_snapshot(b"8 4026531840\nmountinfo")

    def test_builds_valid_envelope_from_one_open_engine_session(self):
        result, session, opener_calls, host_calls = _run()
        self.assertTrue(result.valid, result.diagnostics)
        self.assertIsNotNone(result.request)
        self.assertIsNotNone(result.envelope)
        self.assertTrue(result.validation.valid)
        self.assertEqual(len(result.request.nonce), 64)
        self.assertEqual(result.envelope.host_include_path, HOST_PATH)
        self.assertEqual(result.envelope.runtime_include_path, RUNTIME_PATH)
        self.assertEqual(result.envelope.engine_id, "engine-123")
        self.assertEqual(host_calls, [HOST_PATH, HOST_PATH])
        self.assertEqual(len(result.host_samples), 2)
        self.assertEqual(len(result.container_samples), 2)
        self.assertEqual(result.repeated_identity_gate.status, "MATCHED")
        self.assertEqual(result.filesystem_profile_gate.status, "SUPPORTED")
        self.assertEqual(len(result.host_profiles), 2)
        self.assertEqual(len(result.container_profiles), 2)
        self.assertEqual(opener_calls, [("/var/run/docker.sock", CONTAINER_ID)])
        self.assertEqual(len(session.stat_paths), 20)
        self.assertTrue(session.closed)
        self.assertGreaterEqual(
            result.envelope.collection_finished_monotonic_ns,
            result.envelope.collection_started_monotonic_ns,
        )

    def test_rejects_missing_host_id_before_open(self):
        result, session, opener_calls, host_calls = _run(expected_host_id=" ")
        self.assertFalse(result.valid)
        self.assertEqual(opener_calls, [])
        self.assertEqual(host_calls, [])
        self.assertFalse(session.closed)

    def test_rejects_engine_session_open_failure(self):
        result, session, opener_calls, host_calls = _run(open_valid=False)
        self.assertFalse(result.valid)
        self.assertIsNone(result.envelope)
        self.assertEqual(host_calls, [])
        self.assertFalse(session.closed)

    def test_rejects_container_collection_failure_before_host_collection(self):
        bad = FakeSession(path_results=[EngineExecResult(False, 1, b"", b"", ("stat failed",))])
        result, session, _, host_calls = _run(session=bad)
        self.assertFalse(result.valid)
        self.assertEqual(host_calls, [])
        self.assertTrue(session.closed)

    def test_rejects_mount_path_mismatch(self):
        result, session, _, host_calls = _run(expected_host_path="/opt/other/managed.conf")
        self.assertFalse(result.valid)
        self.assertEqual(host_calls, [])
        self.assertTrue(any("no Docker bind mount" in item for item in result.diagnostics))
        self.assertTrue(session.closed)

    def test_rejects_host_filesystem_collection_failure(self):
        failed = FilesystemCollectionResult(False, None, ("host permission denied",))
        result, session, _, host_calls = _run(host_result=failed)
        self.assertFalse(result.valid)
        self.assertEqual(host_calls, [HOST_PATH])
        self.assertTrue(any("permission denied" in item for item in result.diagnostics))
        self.assertTrue(session.closed)

    def test_rejects_host_collector_exception(self):
        result, session, _, host_calls = _run(host_exception=True)
        self.assertFalse(result.valid)
        self.assertEqual(host_calls, [HOST_PATH])
        self.assertTrue(any("collector failed closed" in item for item in result.diagnostics))
        self.assertTrue(session.closed)

    def test_close_time_peer_drift_blocks_transaction(self):
        session = FakeSession(close_diagnostics=("Engine peer process identity changed",))
        result, session, _, host_calls = _run(session=session)
        self.assertFalse(result.valid)
        self.assertEqual(host_calls, [HOST_PATH, HOST_PATH])
        self.assertIsNone(result.envelope)
        self.assertTrue(any("identity changed" in item for item in result.diagnostics))
        self.assertTrue(session.closed)

    def test_rejects_wrong_host_inspection_path(self):
        wrong = FilesystemCollectionResult(True, _inspection("/opt/nginx/wrong.conf"), ())
        result, session, _, host_calls = _run(host_result=wrong)
        self.assertFalse(result.valid)
        self.assertTrue(any("does not match the Engine-derived" in item for item in result.diagnostics))
        self.assertTrue(session.closed)

    def test_rejects_wrong_container_id_from_session(self):
        session = FakeSession()
        session.engine_result = EngineAPIResult(
            True, "/var/run/docker.sock", session.engine_result.peer_identity,
            "engine-123", "1.47", "28.0.1", "b" * 64,
            session.engine_result.mounts, (),
        )
        result, session, _, host_calls = _run(session=session)
        self.assertFalse(result.valid)
        self.assertEqual(host_calls, [])
        self.assertTrue(any("container ID" in item for item in result.diagnostics))

    def test_rejects_session_close_exception(self):
        class RaisingCloseSession(FakeSession):
            def close(self):
                self.closed = True
                raise OSError("close failed")
        session = RaisingCloseSession()
        result, session, _, _ = _run(session=session)
        self.assertFalse(result.valid)
        self.assertTrue(any("close failed" in item for item in result.diagnostics))


    def test_blocks_host_identity_drift_between_samples(self):
        results = [
            FilesystemCollectionResult(True, _inspection(HOST_PATH), (), (1, 1, 36, 36, 36)),
            FilesystemCollectionResult(True, _inspection(HOST_PATH, 100), (), (1, 1, 36, 36, 36)),
        ]
        result, session, _, host_calls = _run(host_results=results)
        self.assertFalse(result.valid)
        self.assertEqual(host_calls, [HOST_PATH, HOST_PATH])
        self.assertEqual(result.repeated_identity_gate.status, "MISMATCHED")
        self.assertIsNone(result.envelope)
        self.assertTrue(session.closed)

    def test_blocks_container_identity_drift_between_samples(self):
        walks = _container_walk() + _container_walk() + _container_walk(100) + _container_walk(100)
        session = FakeSession(path_results=walks)
        result, session, _, host_calls = _run(session=session)
        self.assertFalse(result.valid)
        self.assertEqual(host_calls, [HOST_PATH, HOST_PATH])
        self.assertEqual(result.repeated_identity_gate.status, "MISMATCHED")
        self.assertIsNone(result.envelope)
        self.assertTrue(session.closed)

    def test_namespace_identity_drift_blocks_envelope(self):
        values = [MountNamespaceIdentity(8, 4026531840), MountNamespaceIdentity(8, 4026531841)]
        result, session, _, _ = _run(host_namespace_samples=values)
        self.assertFalse(result.valid)
        self.assertIsNone(result.envelope)
        self.assertTrue(any("host mount namespace identity changed between observations" in x for x in result.diagnostics))

    def test_container_path_namespace_mismatch_blocks_envelope(self):
        session = FakeSession()
        session.walk_namespace_results = [(8, 4026531842)] * 20
        result, session, _, _ = _run(session=session)
        self.assertFalse(result.valid)
        self.assertIsNone(result.envelope)
        self.assertTrue(any("does not match mountinfo snapshot" in item for item in result.diagnostics))

    def test_overlay_container_profile_blocks_envelope(self):
        overlay = "1 0 0:42 / / rw - overlay overlay rw\n41 1 0:42 / /etc/nginx rw - overlay overlay rw"
        result, session, _, _ = _run(container_mountinfos=[overlay, overlay])
        self.assertFalse(result.valid)
        self.assertEqual(result.filesystem_profile_gate.status, "INDETERMINATE")
        self.assertIsNone(result.envelope)
        self.assertTrue(session.closed)

    def test_host_mountinfo_device_drift_blocks_envelope(self):
        first = "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n36 1 8:1 / /opt/nginx rw - ext4 /dev/vda1 rw\n"
        second = "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n36 1 8:2 / /opt/nginx rw - ext4 /dev/vdb1 rw"
        result, session, _, _ = _run(host_mountinfos=[first, second])
        self.assertFalse(result.valid)
        self.assertEqual(result.filesystem_profile_gate.status, "MISMATCHED")
        self.assertIsNone(result.envelope)
        self.assertTrue(session.closed)

    def test_container_mountinfo_drift_blocks_envelope(self):
        first = "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n41 1 8:1 / /etc/nginx rw - ext4 /dev/vda1 rw\n"
        second = "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n42 1 8:1 / /etc/nginx rw - ext4 /dev/vda1 rw"
        result, session, _, _ = _run(container_mountinfos=[first, second])
        self.assertFalse(result.valid)
        self.assertEqual(result.filesystem_profile_gate.status, "MISMATCHED")
        self.assertIsNone(result.envelope)
        self.assertTrue(session.closed)

    def test_host_mount_table_change_during_path_sample_blocks_envelope(self):
        first = "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n36 1 8:1 / /opt/nginx rw - ext4 /dev/vda1 rw\n"
        changed = "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n37 1 8:1 / /opt/nginx rw - ext4 /dev/vda1 rw\n"
        result, session, _, _ = _run(host_mountinfos=[first, changed, first, first])
        self.assertFalse(result.valid)
        self.assertIsNone(result.envelope)
        self.assertTrue(any("host mount table changed around filesystem sample 1" in item for item in result.diagnostics))
        self.assertTrue(session.closed)

    def test_container_mount_table_change_during_path_sample_blocks_envelope(self):
        first = "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n41 1 8:1 / /etc/nginx rw - ext4 /dev/vda1 rw\n"
        changed = "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n42 1 8:1 / /etc/nginx rw - ext4 /dev/vda1 rw\n"
        result, session, _, _ = _run(container_mountinfos=[first, changed, first, first])
        self.assertFalse(result.valid)
        self.assertIsNone(result.envelope)
        self.assertTrue(any("container mount table changed around filesystem sample 1" in item for item in result.diagnostics))
        self.assertTrue(session.closed)

    def test_host_mountinfo_reader_failure_blocks_envelope(self):
        session = FakeSession()
        def broken_reader():
            raise OSError("mount namespace unavailable")
        result = collect_local_host_evidence_transaction(
            socket_path="/var/run/docker.sock", container_id=CONTAINER_ID,
            expected_host_id="local-host", expected_host_path=HOST_PATH,
            expected_runtime_path=RUNTIME_PATH,
            session_opener=lambda *args, **kwargs: EngineSessionOpenResult(True, session, session.engine_result, ()),
            host_mountinfo_snapshot_reader=broken_reader,
        )
        self.assertFalse(result.valid)
        self.assertIsNone(result.envelope)
        self.assertTrue(session.closed)

    def test_container_mountinfo_exec_failure_blocks_envelope(self):
        session = FakeSession()
        session.mountinfo_results = []
        result, session, _, _ = _run(session=session)
        self.assertFalse(result.valid)
        self.assertIsNone(result.envelope)
        self.assertTrue(any("container mountinfo before snapshot 1" in item for item in result.diagnostics))
        self.assertTrue(session.closed)

if __name__ == "__main__":
    unittest.main()
