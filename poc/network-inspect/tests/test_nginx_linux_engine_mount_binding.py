#!/usr/bin/env python3
"""Tests for binding Engine API mount observations to exact paths."""
from __future__ import annotations

import unittest

import _loader  # noqa: F401
from nginx_host_evidence import EnginePeerIdentity
from nginx_linux_engine_api import EngineAPIResult, EngineMount
from nginx_linux_engine_mount_binding import bind_engine_mount_to_expected_paths


CONTAINER_ID = "a" * 64
PEER = EnginePeerIdentity(4321, 123456, 0, 0, "/usr/bin/dockerd")


def _engine_result(*, valid=True, container_id=CONTAINER_ID, engine_id="engine-123",
                   peer=PEER, mounts=None):
    if mounts is None:
        mounts = (EngineMount("bind", "/opt/nginx", "/etc/nginx", False),)
    return EngineAPIResult(
        valid=valid, socket_path="/var/run/docker.sock", peer_identity=peer,
        engine_id=engine_id, api_version="1.47", engine_version="28.0.1",
        container_id=container_id, mounts=tuple(mounts), diagnostics=(),
    )


class TestEngineMountBinding(unittest.TestCase):
    def test_binds_exact_engine_mount_and_preserves_provenance(self):
        result = bind_engine_mount_to_expected_paths(
            _engine_result(),
            expected_container_id=CONTAINER_ID,
            expected_host_path="/opt/nginx/stream.d/managed.conf",
            expected_runtime_path="/etc/nginx/stream.d/managed.conf",
        )
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(result.binding.engine_id, "engine-123")
        self.assertEqual(result.binding.container_id, CONTAINER_ID)
        self.assertEqual(result.binding.engine_peer, PEER)
        self.assertEqual(result.binding.mapping.mount_source, "/opt/nginx")
        self.assertEqual(result.binding.mapping.mount_destination, "/etc/nginx")
        self.assertEqual(result.binding.mapping.relative_path, "stream.d/managed.conf")

    def test_rejects_non_engine_api_result(self):
        result = bind_engine_mount_to_expected_paths(
            {}, expected_container_id=CONTAINER_ID,
            expected_host_path="/opt/a", expected_runtime_path="/etc/a",
        )
        self.assertFalse(result.valid)
        self.assertIsNone(result.binding)

    def test_rejects_invalid_engine_api_result(self):
        result = bind_engine_mount_to_expected_paths(
            _engine_result(valid=False), expected_container_id=CONTAINER_ID,
            expected_host_path="/opt/nginx/a", expected_runtime_path="/etc/nginx/a",
        )
        self.assertFalse(result.valid)
        self.assertIn("Engine API result is not valid", result.diagnostics)

    def test_rejects_container_id_mismatch(self):
        result = bind_engine_mount_to_expected_paths(
            _engine_result(container_id="b" * 64),
            expected_container_id=CONTAINER_ID,
            expected_host_path="/opt/nginx/a", expected_runtime_path="/etc/nginx/a",
        )
        self.assertFalse(result.valid)
        self.assertIn("Engine API result container ID does not match expected container ID", result.diagnostics)

    def test_rejects_invalid_expected_container_id(self):
        result = bind_engine_mount_to_expected_paths(
            _engine_result(), expected_container_id="short",
            expected_host_path="/opt/nginx/a", expected_runtime_path="/etc/nginx/a",
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("full lowercase" in item for item in result.diagnostics))

    def test_rejects_missing_engine_id(self):
        result = bind_engine_mount_to_expected_paths(
            _engine_result(engine_id=" "), expected_container_id=CONTAINER_ID,
            expected_host_path="/opt/nginx/a", expected_runtime_path="/etc/nginx/a",
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("Engine ID" in item for item in result.diagnostics))

    def test_rejects_missing_peer_identity(self):
        result = bind_engine_mount_to_expected_paths(
            _engine_result(peer=None), expected_container_id=CONTAINER_ID,
            expected_host_path="/opt/nginx/a", expected_runtime_path="/etc/nginx/a",
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("peer identity" in item for item in result.diagnostics))

    def test_rejects_non_root_peer(self):
        peer = EnginePeerIdentity(4321, 123456, 1000, 0, "/usr/bin/dockerd")
        result = bind_engine_mount_to_expected_paths(
            _engine_result(peer=peer), expected_container_id=CONTAINER_ID,
            expected_host_path="/opt/nginx/a", expected_runtime_path="/etc/nginx/a",
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("not rootful" in item for item in result.diagnostics))

    def test_rejects_unapproved_peer_executable(self):
        peer = EnginePeerIdentity(4321, 123456, 0, 0, "/opt/dockerd")
        result = bind_engine_mount_to_expected_paths(
            _engine_result(peer=peer), expected_container_id=CONTAINER_ID,
            expected_host_path="/opt/nginx/a", expected_runtime_path="/etc/nginx/a",
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("allowlist" in item for item in result.diagnostics))

    def test_rejects_no_matching_mount(self):
        result = bind_engine_mount_to_expected_paths(
            _engine_result(), expected_container_id=CONTAINER_ID,
            expected_host_path="/opt/other/a", expected_runtime_path="/etc/nginx/a",
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("no Docker bind mount" in item for item in result.diagnostics))

    def test_rejects_multiple_matching_mounts(self):
        mounts = (
            EngineMount("bind", "/opt/nginx", "/etc/nginx", False),
            EngineMount("bind", "/opt/nginx", "/etc/nginx", False),
        )
        result = bind_engine_mount_to_expected_paths(
            _engine_result(mounts=mounts), expected_container_id=CONTAINER_ID,
            expected_host_path="/opt/nginx/a", expected_runtime_path="/etc/nginx/a",
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("ambiguous" in item for item in result.diagnostics))

    def test_rejects_shadowing_mount(self):
        mounts = (
            EngineMount("bind", "/opt/nginx", "/etc/nginx", False),
            EngineMount("volume", "/var/lib/docker/volumes/v/_data", "/etc/nginx/stream.d", True),
        )
        result = bind_engine_mount_to_expected_paths(
            _engine_result(mounts=mounts), expected_container_id=CONTAINER_ID,
            expected_host_path="/opt/nginx/stream.d/a", expected_runtime_path="/etc/nginx/stream.d/a",
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("overlays" in item for item in result.diagnostics))

    def test_rejects_invalid_path_pair(self):
        result = bind_engine_mount_to_expected_paths(
            _engine_result(), expected_container_id=CONTAINER_ID,
            expected_host_path="/opt/nginx/../secret", expected_runtime_path="/etc/nginx/secret",
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("normalized non-root" in item for item in result.diagnostics))

    def test_rejects_mutable_mount_collection(self):
        engine = _engine_result()
        engine = EngineAPIResult(
            valid=engine.valid, socket_path=engine.socket_path,
            peer_identity=engine.peer_identity, engine_id=engine.engine_id,
            api_version=engine.api_version, engine_version=engine.engine_version,
            container_id=engine.container_id, mounts=list(engine.mounts),
            diagnostics=engine.diagnostics,
        )
        result = bind_engine_mount_to_expected_paths(
            engine, expected_container_id=CONTAINER_ID,
            expected_host_path="/opt/nginx/a", expected_runtime_path="/etc/nginx/a",
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("immutable tuple" in item for item in result.diagnostics))


if __name__ == "__main__":
    unittest.main()
