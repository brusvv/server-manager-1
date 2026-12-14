#!/usr/bin/env python3
"""Tests for pure host/container evidence envelope validation."""
from __future__ import annotations

import unittest

import _loader  # noqa: F401
from nginx_filesystem_inspector import inspect_path_evidence
from nginx_linux_filesystem_profile import inspect_filesystem_profile
from nginx_host_evidence import (
    BindMountEvidence,
    EnginePeerIdentity,
    MountNamespaceIdentity,
    MountInfoSnapshotEvidence,
    HostEvidenceEnvelope,
    HostEvidenceRequest,
    validate_host_evidence_envelope,
)

COLLECTION = "123e4567-e89b-42d3-a456-426614174000"
NONCE = "a" * 64
HOST_ID = "engine-host-01"
SOCKET = "/var/run/docker.sock"
CONTAINER = "0123456789abcdef" * 4
HOST_PATH = "/srv/server-manager/stream.conf"
RUNTIME_PATH = "/etc/nginx/server-manager/stream.conf"


def _profile(path, mountinfo):
    return inspect_filesystem_profile(path, mountinfo)


def _filesystem(path, inode_delta=0):
    parts = path.strip("/").split("/")
    paths = ("/",) + tuple("/" + "/".join(parts[:i]) for i in range(1, len(parts) + 1))
    observations = []
    for index, component in enumerate(paths):
        leaf = index == len(paths) - 1
        observations.append({
            "path": component,
            "kind": "regular" if leaf else "directory",
            "mode": 0o644 if leaf else 0o755,
            "uid": 0,
            "gid": 0,
            "device": 2049,
            "inode": (22 + inode_delta) if component == path else (20 if component.endswith("/server-manager") else index + 10),
            "is_symlink": False,
        })
    return inspect_path_evidence(path, observations)


def _request(**changes):
    values = {
        "protocol_version": 8,
        "collection_id": COLLECTION,
        "nonce": NONCE,
        "expected_host_id": HOST_ID,
        "expected_engine_socket_path": SOCKET,
        "expected_container_id": CONTAINER,
        "expected_host_include_path": HOST_PATH,
        "expected_runtime_include_path": RUNTIME_PATH,
    }
    values.update(changes)
    return HostEvidenceRequest(**values)


def _envelope(**changes):
    values = {
        "protocol_version": 8,
        "collection_id": COLLECTION,
        "nonce": NONCE,
        "host_id": HOST_ID,
        "engine_socket_path": SOCKET,
        "engine_id": "engine-id-abc",
        "engine_peer": EnginePeerIdentity(
            pid=1234,
            start_time_ticks=987654,
            effective_uid=0,
            effective_gid=0,
            executable_path="/usr/bin/dockerd",
        ),
        "container_id": CONTAINER,
        "mount": BindMountEvidence(
            mount_type="bind",
            source="/srv/server-manager",
            destination="/etc/nginx/server-manager",
            read_write=True,
        ),
        "host_include_path": HOST_PATH,
        "runtime_include_path": RUNTIME_PATH,
        "host_filesystem_inspection": _filesystem(HOST_PATH),
        "container_filesystem_inspection": _filesystem(RUNTIME_PATH),
        "host_filesystem_samples": (_filesystem(HOST_PATH), _filesystem(HOST_PATH)),
        "container_filesystem_samples": (_filesystem(RUNTIME_PATH), _filesystem(RUNTIME_PATH)),
        "host_filesystem_profiles": (_profile(HOST_PATH, "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n36 1 8:1 / /srv rw - ext4 /dev/vda1 rw"), _profile(HOST_PATH, "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n36 1 8:1 / /srv rw - ext4 /dev/vda1 rw")),
        "container_filesystem_profiles": (_profile(RUNTIME_PATH, "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n41 1 8:1 / /etc/nginx/server-manager rw - ext4 /dev/vda1 rw"), _profile(RUNTIME_PATH, "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n41 1 8:1 / /etc/nginx/server-manager rw - ext4 /dev/vda1 rw")),
        "host_mount_namespace_samples": (MountNamespaceIdentity(8, 4026531840),) * 2,
        "container_mount_namespace_samples": (MountNamespaceIdentity(8, 4026531841),) * 2,
        "host_mountinfo_before_samples": (MountInfoSnapshotEvidence(MountNamespaceIdentity(8, 4026531840), "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n36 1 8:1 / /srv rw - ext4 /dev/vda1 rw"),) * 2,
        "host_mountinfo_samples": (MountInfoSnapshotEvidence(MountNamespaceIdentity(8, 4026531840), "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n36 1 8:1 / /srv rw - ext4 /dev/vda1 rw"),) * 2,
        "container_mountinfo_before_samples": (MountInfoSnapshotEvidence(MountNamespaceIdentity(8, 4026531841), "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n41 1 8:1 / /etc/nginx/server-manager rw - ext4 /dev/vda1 rw"),) * 2,
        "container_mountinfo_samples": (MountInfoSnapshotEvidence(MountNamespaceIdentity(8, 4026531841), "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n41 1 8:1 / /etc/nginx/server-manager rw - ext4 /dev/vda1 rw"),) * 2,
        "host_filesystem_namespace_samples": (MountNamespaceIdentity(8, 4026531840),) * 2,
        "container_filesystem_namespace_samples": (MountNamespaceIdentity(8, 4026531841),) * 4,
        "host_mount_id_samples": ((1, 36, 36, 36),) * 2,
        "container_mount_id_samples": ((1, 1, 41, 41, 41),) * 4,
        "collection_started_monotonic_ns": 100,
        "collection_finished_monotonic_ns": 200,
    }
    values.update(changes)
    return HostEvidenceEnvelope(**values)


class TestHostEvidenceEnvelope(unittest.TestCase):
    def test_complete_bound_envelope_is_valid(self):
        result = validate_host_evidence_envelope(_request(), _envelope())
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(result.diagnostics, ())

    def test_wrong_request_type_is_rejected(self):
        result = validate_host_evidence_envelope({}, _envelope())
        self.assertFalse(result.valid)
        self.assertIn("request must be HostEvidenceRequest", result.diagnostics)

    def test_wrong_envelope_type_is_rejected(self):
        result = validate_host_evidence_envelope(_request(), {})
        self.assertFalse(result.valid)
        self.assertIn("envelope must be HostEvidenceEnvelope", result.diagnostics)

    def test_nonce_mismatch_is_rejected(self):
        result = validate_host_evidence_envelope(_request(), _envelope(nonce="b" * 64))
        self.assertFalse(result.valid)
        self.assertIn("nonce does not match request", result.diagnostics)

    def test_malformed_request_nonce_is_rejected(self):
        result = validate_host_evidence_envelope(_request(nonce="not-a-nonce"), _envelope())
        self.assertFalse(result.valid)
        self.assertTrue(any("request nonce" in item for item in result.diagnostics))

    def test_collection_id_mismatch_is_rejected(self):
        result = validate_host_evidence_envelope(
            _request(), _envelope(collection_id="123e4567-e89b-42d3-a456-426614174001")
        )
        self.assertFalse(result.valid)
        self.assertIn("collection_id does not match request", result.diagnostics)

    def test_host_identity_mismatch_is_rejected(self):
        result = validate_host_evidence_envelope(_request(), _envelope(host_id="other-host"))
        self.assertFalse(result.valid)
        self.assertIn("host_id does not match request", result.diagnostics)

    def test_engine_socket_mismatch_is_rejected(self):
        result = validate_host_evidence_envelope(
            _request(), _envelope(engine_socket_path="/run/other.sock")
        )
        self.assertFalse(result.valid)
        self.assertIn("engine_socket_path does not match request", result.diagnostics)

    def test_container_identity_mismatch_is_rejected(self):
        result = validate_host_evidence_envelope(_request(), _envelope(container_id="f" * 64))
        self.assertFalse(result.valid)
        self.assertIn("container_id does not match request", result.diagnostics)

    def test_invalid_request_container_id_is_rejected(self):
        result = validate_host_evidence_envelope(_request(expected_container_id="short"), _envelope())
        self.assertFalse(result.valid)
        self.assertTrue(any("full lowercase 64-character ID" in item for item in result.diagnostics))

    def test_non_bind_mount_is_rejected(self):
        result = validate_host_evidence_envelope(
            _request(), _envelope(mount=BindMountEvidence("volume", "/srv/server-manager",
                                                          "/etc/nginx/server-manager", True))
        )
        self.assertFalse(result.valid)
        self.assertIn("mount.mount_type must be 'bind'", result.diagnostics)

    def test_host_path_must_be_derived_from_mount(self):
        result = validate_host_evidence_envelope(
            _request(), _envelope(host_include_path="/tmp/attacker.conf")
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("derived from bind mount" in item for item in result.diagnostics))

    def test_runtime_path_outside_mount_is_rejected(self):
        result = validate_host_evidence_envelope(
            _request(expected_runtime_include_path="/var/tmp/stream.conf"),
            _envelope(runtime_include_path="/var/tmp/stream.conf"),
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("outside the bind mount destination" in item for item in result.diagnostics))

    def test_host_filesystem_path_mismatch_is_rejected(self):
        result = validate_host_evidence_envelope(
            _request(),
            _envelope(host_filesystem_inspection=_filesystem("/tmp/other.conf")),
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("host_filesystem_inspection.path" in item for item in result.diagnostics))

    def test_invalid_filesystem_inspection_is_rejected(self):
        invalid = inspect_path_evidence(HOST_PATH, [])
        result = validate_host_evidence_envelope(
            _request(), _envelope(host_filesystem_inspection=invalid)
        )
        self.assertFalse(result.valid)
        self.assertIn("host_filesystem_inspection is not valid", result.diagnostics)

    def test_invalid_engine_peer_pid_is_rejected(self):
        peer = EnginePeerIdentity(0, 10, 0, 0, "/usr/bin/dockerd")
        result = validate_host_evidence_envelope(_request(), _envelope(engine_peer=peer))
        self.assertFalse(result.valid)
        self.assertIn("engine_peer.pid must be a positive integer", result.diagnostics)

    def test_boolean_peer_uid_is_rejected(self):
        peer = EnginePeerIdentity(1234, 10, True, 0, "/usr/bin/dockerd")
        result = validate_host_evidence_envelope(_request(), _envelope(engine_peer=peer))
        self.assertFalse(result.valid)
        self.assertIn("engine_peer.effective_uid must be a non-negative integer", result.diagnostics)

    def test_collection_time_reversal_is_rejected(self):
        result = validate_host_evidence_envelope(
            _request(),
            _envelope(collection_started_monotonic_ns=300, collection_finished_monotonic_ns=200),
        )
        self.assertFalse(result.valid)
        self.assertIn("collection_finished_monotonic_ns precedes collection start", result.diagnostics)

    def test_boolean_protocol_version_is_rejected(self):
        result = validate_host_evidence_envelope(
            _request(protocol_version=True), _envelope()
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("protocol_version" in item for item in result.diagnostics))

    def test_missing_engine_id_is_rejected(self):
        result = validate_host_evidence_envelope(_request(), _envelope(engine_id=" "))
        self.assertFalse(result.valid)
        self.assertIn("engine_id must be a non-empty string", result.diagnostics)


    def test_filesystem_namespace_sample_must_match_mountinfo_snapshot(self):
        values = (MountNamespaceIdentity(8, 4026531850), MountNamespaceIdentity(8, 4026531840))
        result = validate_host_evidence_envelope(_request(), _envelope(host_filesystem_namespace_samples=values))
        self.assertFalse(result.valid)
        self.assertTrue(any("does not match its associated mountinfo namespace" in item for item in result.diagnostics))

    def test_mountinfo_snapshot_namespace_mismatch_is_rejected(self):
        snapshot = MountInfoSnapshotEvidence(MountNamespaceIdentity(8, 4026531850), "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n36 1 8:1 / /srv rw - ext4 /dev/vda1 rw")
        result = validate_host_evidence_envelope(_request(), _envelope(host_mountinfo_samples=(snapshot, snapshot)))
        self.assertFalse(result.valid)
        self.assertTrue(any("namespace identity does not match" in item for item in result.diagnostics))

    def test_mountinfo_snapshot_content_must_reproduce_profile(self):
        snapshot = MountInfoSnapshotEvidence(MountNamespaceIdentity(8, 4026531840), "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n36 1 8:2 / /srv rw - ext4 /dev/vdb1 rw")
        result = validate_host_evidence_envelope(_request(), _envelope(host_mountinfo_samples=(snapshot, snapshot)))
        self.assertFalse(result.valid)
        self.assertTrue(any("does not reproduce its filesystem profile" in item for item in result.diagnostics))

    def test_mountinfo_snapshot_namespace_mismatch_is_rejected(self):
        snapshot = MountInfoSnapshotEvidence(MountNamespaceIdentity(8, 4026531850), "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n36 1 8:1 / /srv rw - ext4 /dev/vda1 rw")
        result = validate_host_evidence_envelope(_request(), _envelope(host_mountinfo_samples=(snapshot, snapshot)))
        self.assertFalse(result.valid)
        self.assertTrue(any("namespace identity does not match" in item for item in result.diagnostics))

    def test_mountinfo_snapshot_content_must_reproduce_profile(self):
        snapshot = MountInfoSnapshotEvidence(MountNamespaceIdentity(8, 4026531840), "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n36 1 8:2 / /srv rw - ext4 /dev/vdb1 rw")
        result = validate_host_evidence_envelope(_request(), _envelope(host_mountinfo_samples=(snapshot, snapshot)))
        self.assertFalse(result.valid)
        self.assertTrue(any("does not reproduce its filesystem profile" in item for item in result.diagnostics))

    def test_host_mountinfo_before_after_mismatch_is_rejected(self):
        before = MountInfoSnapshotEvidence(MountNamespaceIdentity(8, 4026531840), "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n36 1 8:1 / /srv rw - ext4 /dev/vda1 rw")
        after = MountInfoSnapshotEvidence(MountNamespaceIdentity(8, 4026531840), "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n37 1 8:1 / /srv rw - ext4 /dev/vda1 rw")
        result = validate_host_evidence_envelope(_request(), _envelope(host_mountinfo_before_samples=(before, before), host_mountinfo_samples=(after, after)))
        self.assertFalse(result.valid)
        self.assertTrue(any("host_mountinfo sample 1 mount table changed" in item for item in result.diagnostics))

    def test_container_mountinfo_namespace_before_after_mismatch_is_rejected(self):
        before = MountInfoSnapshotEvidence(MountNamespaceIdentity(8, 4026531841), "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n41 1 8:1 / /etc/nginx/server-manager rw - ext4 /dev/vda1 rw")
        after = MountInfoSnapshotEvidence(MountNamespaceIdentity(8, 4026531842), "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n41 1 8:1 / /etc/nginx/server-manager rw - ext4 /dev/vda1 rw")
        result = validate_host_evidence_envelope(_request(), _envelope(container_mountinfo_before_samples=(before, before), container_mountinfo_samples=(after, after)))
        self.assertFalse(result.valid)
        self.assertTrue(any("container_mountinfo sample 1 namespace identity changed" in item for item in result.diagnostics))

    def test_host_component_mount_id_must_match_mountinfo(self):
        result = validate_host_evidence_envelope(_request(), _envelope(host_mount_id_samples=((1, 35, 36, 36),) * 2))
        self.assertFalse(result.valid)
        self.assertTrue(any("mount ID does not match mountinfo" in item for item in result.diagnostics))

    def test_container_mount_id_samples_must_cover_both_walks(self):
        result = validate_host_evidence_envelope(_request(), _envelope(container_mount_id_samples=((1, 1, 41, 41, 41),) * 2))
        self.assertFalse(result.valid)
        self.assertTrue(any("exactly 4 component-aligned mount ID samples" in item for item in result.diagnostics))
    def test_namespace_identity_drift_is_rejected(self):
        values = (MountNamespaceIdentity(8, 4026531840), MountNamespaceIdentity(8, 4026531842))
        result = validate_host_evidence_envelope(_request(), _envelope(host_mount_namespace_samples=values))
        self.assertFalse(result.valid)
        self.assertIn("host_mount_namespace_samples changed between observations", result.diagnostics)

    def test_overlay_profile_evidence_is_rejected(self):
        overlay = _profile(RUNTIME_PATH, "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n41 1 0:42 / /etc/nginx/server-manager rw - overlay overlay rw")
        result = validate_host_evidence_envelope(_request(), _envelope(container_filesystem_profiles=(overlay, overlay)))
        self.assertFalse(result.valid)
        self.assertTrue(any("OverlayFS" in item for item in result.diagnostics))

    def test_cross_device_profile_evidence_is_rejected(self):
        other = _profile(RUNTIME_PATH, "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n41 1 8:2 / /etc/nginx/server-manager rw - ext4 /dev/vdb1 rw")
        result = validate_host_evidence_envelope(_request(), _envelope(container_filesystem_profiles=(other, other)))
        self.assertFalse(result.valid)
        self.assertTrue(any("major:minor" in item for item in result.diagnostics))

    def test_profile_mount_drift_is_rejected(self):
        second = _profile(HOST_PATH, "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n37 1 8:1 / /srv rw - ext4 /dev/vda1 rw")
        result = validate_host_evidence_envelope(_request(), _envelope(host_filesystem_profiles=(_envelope().host_filesystem_profiles[0], second)))
        self.assertFalse(result.valid)
        self.assertTrue(any("mount identity changed" in item for item in result.diagnostics))

    def test_repeated_host_identity_drift_is_rejected(self):
        samples = (_filesystem(HOST_PATH), _filesystem(HOST_PATH, inode_delta=100))
        result = validate_host_evidence_envelope(_request(), _envelope(host_filesystem_samples=samples))
        self.assertFalse(result.valid)
        self.assertTrue(any("different (st_dev, st_ino)" in item for item in result.diagnostics))

    def test_repeated_container_identity_drift_is_rejected(self):
        samples = (_filesystem(RUNTIME_PATH), _filesystem(RUNTIME_PATH, inode_delta=100))
        result = validate_host_evidence_envelope(_request(), _envelope(container_filesystem_samples=samples))
        self.assertFalse(result.valid)
        self.assertTrue(any("different (st_dev, st_ino)" in item for item in result.diagnostics))

if __name__ == "__main__":
    unittest.main()
