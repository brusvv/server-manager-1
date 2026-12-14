#!/usr/bin/env python3
"""Tests for complete container filesystem collection over verified Engine API."""
from __future__ import annotations

import unittest

import _loader  # noqa: F401
from nginx_filesystem_inspector import FilesystemInspection
from nginx_linux_engine_api import EngineAPIResult
from nginx_linux_engine_session import EngineExecResult, EngineSessionOpenResult
from nginx_linux_engine_filesystem import collect_container_path_over_engine_session

CONTAINER_ID = "a" * 64
TARGET = "/etc/nginx/stream.d/managed.conf"


class FakeSession:
    def __init__(self, path_results, *, version=None, close_diagnostics=()):
        self.path_results = list(path_results)
        self.engine_result = _engine_result()
        self.container_id = CONTAINER_ID
        self.version = version or EngineExecResult(
            True, 0, b"stat (GNU coreutils) 9.4\n", b"", ()
        )
        self.close_diagnostics = close_diagnostics
        self.closed = False
        self.stat_paths = []
        self.namespace_results = [(8, 4026531840)] * 10
        self.mount_id_results = None

    def run_stat_version(self):
        return self.version

    def run_stat_path(self, path):
        self.stat_paths.append(path)
        if not self.path_results:
            return EngineExecResult(False, 1, b"", b"missing", ("no fixture result",))
        return self.path_results.pop(0)

    def run_stat_path_snapshot(self, path):
        result = self.run_stat_path(path)
        device, inode = self.namespace_results.pop(0)
        mount_id = self.mount_id_results.pop(0) if self.mount_id_results is not None else (41 if path == "/etc/nginx" or path.startswith("/etc/nginx/") else 1)
        if not result.valid:
            return result
        output = f"SMST2 {device} {inode} {mount_id}\n".encode() + result.stdout + f"SMST2-END {device} {inode}\n".encode()
        return EngineExecResult(True, 0, output, b"", ())

    def close(self):
        self.closed = True
        return self.close_diagnostics


def _stat(mode, uid, gid, device, inode):
    return EngineExecResult(True, 0,
                            f"{mode:x} {uid} {gid} {device} {inode}\n".encode(),
                            b"", ())


def _valid_walk(*, leaf_inode=5):
    return [
        _stat(0o040755, 0, 0, 8, 1),
        _stat(0o040755, 0, 0, 8, 2),
        _stat(0o040755, 0, 0, 8, 3),
        _stat(0o040755, 0, 0, 8, 4),
        _stat(0o100644, 0, 0, 8, leaf_inode),
    ]


def _engine_result():
    return EngineAPIResult(
        True, "/var/run/docker.sock", None, "engine-123", "1.47", "28.0.1",
        CONTAINER_ID, (), (),
    )


def _run(session=None, *, version=None, open_valid=True, close_diagnostics=(),
         expected_uid=None):
    if session is None:
        session = FakeSession(_valid_walk() + _valid_walk(),
                              version=version, close_diagnostics=close_diagnostics)
    calls = []
    def opener(socket_path, container_id, **kwargs):
        calls.append((socket_path, container_id))
        return EngineSessionOpenResult(
            open_valid, session if open_valid else None,
            _engine_result() if open_valid else None,
            () if open_valid else ("peer check failed",),
        )
    result = collect_container_path_over_engine_session(
        socket_path="/var/run/docker.sock",
        container_id=CONTAINER_ID,
        path=TARGET,
        expected_uid=expected_uid,
        session_opener=opener,
    )
    return result, session, calls


class TestEngineFilesystemCollection(unittest.TestCase):
    def test_collects_complete_path_chain_twice(self):
        result, session, calls = _run()
        self.assertTrue(result.valid, result.diagnostics)
        self.assertIsInstance(result.inspection, FilesystemInspection)
        self.assertEqual(result.inspection.path, TARGET)
        self.assertEqual(len(result.inspection.components), 5)
        self.assertEqual(len(session.stat_paths), 10)
        self.assertEqual(len(result.mount_id_samples), 2)
        self.assertEqual(result.mount_id_samples[0], (1, 1, 41, 41, 41))
        self.assertEqual(session.stat_paths[:5], [
            "/", "/etc", "/etc/nginx", "/etc/nginx/stream.d", TARGET
        ])
        self.assertEqual(calls, [("/var/run/docker.sock", CONTAINER_ID)])
        self.assertTrue(session.closed)
        self.assertEqual(result.engine_result.engine_id, "engine-123")

    def test_rejects_non_gnu_stat(self):
        version = EngineExecResult(True, 0, b"stat (BusyBox) 1.36\n", b"", ())
        result, session, _ = _run(version=version)
        self.assertFalse(result.valid)
        self.assertTrue(any("not GNU coreutils" in item for item in result.diagnostics))
        self.assertEqual(session.stat_paths, [])
        self.assertTrue(session.closed)

    def test_rejects_stat_version_command_failure(self):
        version = EngineExecResult(False, 1, b"", b"not found", ("exit 1",))
        result, session, _ = _run(version=version)
        self.assertFalse(result.valid)
        self.assertTrue(any("exit 1" in item for item in result.diagnostics))
        self.assertTrue(session.closed)

    def test_rejects_symlink_parent_and_stops_descendant_probes(self):
        walk = [
            _stat(0o040755, 0, 0, 8, 1),
            _stat(0o120777, 0, 0, 8, 2),
        ]
        session = FakeSession(walk)
        result, session, _ = _run(session)
        self.assertFalse(result.valid)
        self.assertEqual(session.stat_paths, ["/", "/etc"])
        self.assertTrue(any("symlink" in item for item in result.diagnostics))
        self.assertTrue(session.closed)

    def test_rejects_non_directory_parent_and_stops(self):
        walk = [
            _stat(0o040755, 0, 0, 8, 1),
            _stat(0o100644, 0, 0, 8, 2),
        ]
        session = FakeSession(walk)
        result, session, _ = _run(session)
        self.assertFalse(result.valid)
        self.assertEqual(session.stat_paths, ["/", "/etc"])
        self.assertTrue(any("not a directory" in item for item in result.diagnostics))

    def test_rejects_namespace_drift_between_component_stats(self):
        session = FakeSession(_valid_walk() + _valid_walk())
        session.namespace_results = [(8, 4026531840), (8, 4026531841)] + [(8, 4026531840)] * 8
        result, session, _ = _run(session)
        self.assertFalse(result.valid)
        self.assertTrue(any("namespace changed" in item for item in result.diagnostics))
        self.assertTrue(session.closed)

    def test_rejects_namespace_drift_between_repeated_walks(self):
        session = FakeSession(_valid_walk() + _valid_walk())
        session.namespace_results = [(8, 4026531840)] * 5 + [(8, 4026531841)] * 5
        result, session, _ = _run(session)
        self.assertFalse(result.valid)
        self.assertTrue(any("changed between consecutive component walks" in item for item in result.diagnostics))
        self.assertTrue(session.closed)

    def test_rejects_mount_id_drift_between_repeated_walks(self):
        session = FakeSession(_valid_walk() + _valid_walk())
        session.mount_id_results = [1, 1, 41, 41, 41, 1, 1, 41, 41, 99]
        result, session, _ = _run(session)
        self.assertFalse(result.valid)
        self.assertTrue(any("mount IDs changed" in item for item in result.diagnostics))
        self.assertTrue(session.closed)
    def test_rejects_metadata_drift_between_walks(self):
        session = FakeSession(_valid_walk() + _valid_walk(leaf_inode=99))
        result, session, _ = _run(session)
        self.assertFalse(result.valid)
        self.assertTrue(any("changed between consecutive" in item for item in result.diagnostics))
        self.assertTrue(session.closed)

    def test_rejects_stat_command_failure(self):
        failing = EngineExecResult(False, 2, b"", b"denied", ("stat failed",))
        session = FakeSession([failing])
        result, session, _ = _run(session)
        self.assertFalse(result.valid)
        self.assertTrue(any("stat failed" in item for item in result.diagnostics))
        self.assertTrue(session.closed)

    def test_rejects_malformed_stat_output(self):
        malformed = EngineExecResult(True, 0, b"not metadata\n", b"", ())
        session = FakeSession([malformed])
        result, session, _ = _run(session)
        self.assertFalse(result.valid)
        self.assertTrue(any("malformed metadata" in item for item in result.diagnostics))

    def test_rejects_leaf_owner_mismatch(self):
        session = FakeSession(_valid_walk() + _valid_walk())
        result, session, _ = _run(session, expected_uid=1000)
        self.assertFalse(result.valid)
        self.assertTrue(any("owner UID" in item for item in result.diagnostics))

    def test_close_time_peer_drift_blocks_successful_collection(self):
        session = FakeSession(_valid_walk() + _valid_walk(),
                              close_diagnostics=("Engine peer process identity changed",))
        result, session, _ = _run(session)
        self.assertFalse(result.valid)
        self.assertTrue(any("identity changed" in item for item in result.diagnostics))

    def test_open_session_failure_blocks_collection(self):
        result, session, calls = _run(open_valid=False)
        self.assertFalse(result.valid)
        self.assertIsNone(result.inspection)
        self.assertEqual(session.stat_paths, [])
        self.assertFalse(session.closed)
        self.assertTrue(any("peer check failed" in item for item in result.diagnostics))

    def test_rejects_invalid_path_before_opening_session(self):
        calls = []
        def opener(*args, **kwargs):
            calls.append(args)
            return None
        result = collect_container_path_over_engine_session(
            socket_path="/var/run/docker.sock",
            container_id=CONTAINER_ID,
            path="/etc/../shadow",
            session_opener=opener,
        )
        self.assertFalse(result.valid)
        self.assertEqual(calls, [])

    def test_rejects_nonzero_or_stderr_success_from_session(self):
        bad = EngineExecResult(True, 0, b"ok", b"unexpected", ())
        session = FakeSession([bad])
        result, session, _ = _run(session)
        self.assertFalse(result.valid)
        self.assertTrue(any("stat" in item for item in result.diagnostics))

    def test_rejects_session_opener_exception(self):
        def opener(*args, **kwargs):
            raise OSError("socket unavailable")
        result = collect_container_path_over_engine_session(
            socket_path="/var/run/docker.sock",
            container_id=CONTAINER_ID,
            path=TARGET,
            session_opener=opener,
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("opener failed closed" in item for item in result.diagnostics))


if __name__ == "__main__":
    unittest.main()
