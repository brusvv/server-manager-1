#!/usr/bin/env python3
"""Adversarial tests for repeated host/container identity sampling gate."""
from __future__ import annotations

import unittest
from dataclasses import replace

import _loader  # noqa: F401
from nginx_filesystem_inspector import inspect_path_evidence
from nginx_linux_engine_api import EnginePeerIdentity
from nginx_linux_engine_mount_binding import EngineMountBinding, EngineMountBindingResult
from nginx_mount_mapping import BindMountMapping
from nginx_host_container_identity import INDETERMINATE, MATCHED, MISMATCHED
from nginx_repeated_identity_gate import compare_repeated_host_container_samples

HOST = "/opt/nginx/stream.d/managed.conf"
RUNTIME = "/etc/nginx/stream.d/managed.conf"
SOURCE = "/opt/nginx"
DESTINATION = "/etc/nginx"


def inspection(path, *, inode_delta=0, device=8):
    parts = path.strip("/").split("/")
    chain = ("/",) + tuple("/" + "/".join(parts[:i]) for i in range(1, len(parts) + 1))
    observations = []
    for i, component in enumerate(chain):
        directory = i < len(chain) - 1
        if component in (SOURCE, DESTINATION):
            inode = 20
        elif component.endswith("/stream.d"):
            inode = 21
        elif component == path:
            inode = 22 + inode_delta
        else:
            inode = 100 + i + (0 if path == HOST else 1000)
        observations.append({
            "path": component, "kind": "directory" if directory else "regular",
            "mode": 0o755 if directory else 0o644, "uid": 0, "gid": 0,
            "device": device, "inode": inode, "is_symlink": False,
        })
    return inspect_path_evidence(path, observations)


def binding():
    mapping = BindMountMapping(
        host_path=HOST, runtime_path=RUNTIME, mount_source=SOURCE,
        mount_destination=DESTINATION, relative_path="stream.d/managed.conf",
        read_write=False,
    )
    value = EngineMountBinding(
        engine_id="engine-123", container_id="a" * 64,
        engine_peer=EnginePeerIdentity(4321, 123456, 0, 0, "/usr/bin/dockerd"),
        mapping=mapping,
    )
    return EngineMountBindingResult(True, value, ())


class TestRepeatedIdentityGate(unittest.TestCase):
    def setUp(self):
        self.host_a = inspection(HOST)
        self.host_b = inspection(HOST)
        self.container_a = inspection(RUNTIME)
        self.container_b = inspection(RUNTIME)

    def test_all_four_cross_pairs_must_match(self):
        result = compare_repeated_host_container_samples(
            binding_result=binding(), host_samples=(self.host_a, self.host_b),
            container_samples=(self.container_a, self.container_b),
        )
        self.assertEqual(result.status, MATCHED)
        self.assertEqual(len(result.comparisons), 4)
        self.assertEqual(result.engine_id, "engine-123")

    def test_host_drift_is_detected(self):
        result = compare_repeated_host_container_samples(
            binding_result=binding(),
            host_samples=(self.host_a, inspection(HOST, inode_delta=1)),
            container_samples=(self.container_a, self.container_b),
        )
        self.assertEqual(result.status, MISMATCHED)

    def test_container_drift_is_detected(self):
        result = compare_repeated_host_container_samples(
            binding_result=binding(), host_samples=(self.host_a, self.host_b),
            container_samples=(self.container_a, inspection(RUNTIME, inode_delta=1)),
        )
        self.assertEqual(result.status, MISMATCHED)

    def test_simultaneous_drift_is_detected_by_cross_pairs(self):
        result = compare_repeated_host_container_samples(
            binding_result=binding(),
            host_samples=(self.host_a, inspection(HOST, inode_delta=1)),
            container_samples=(self.container_a, inspection(RUNTIME, inode_delta=1)),
        )
        self.assertEqual(result.status, MISMATCHED)

    def test_invalid_sample_is_indeterminate(self):
        result = compare_repeated_host_container_samples(
            binding_result=binding(),
            host_samples=(self.host_a, replace(self.host_b, valid=False)),
            container_samples=(self.container_a, self.container_b),
        )
        self.assertEqual(result.status, INDETERMINATE)

    def test_missing_second_host_sample_is_indeterminate(self):
        result = compare_repeated_host_container_samples(
            binding_result=binding(), host_samples=(self.host_a,),
            container_samples=(self.container_a, self.container_b),
        )
        self.assertEqual(result.status, INDETERMINATE)

    def test_missing_second_container_sample_is_indeterminate(self):
        result = compare_repeated_host_container_samples(
            binding_result=binding(), host_samples=(self.host_a, self.host_b),
            container_samples=(self.container_a,),
        )
        self.assertEqual(result.status, INDETERMINATE)

    def test_wrong_sample_type_is_indeterminate(self):
        result = compare_repeated_host_container_samples(
            binding_result=binding(), host_samples=(self.host_a, object()),
            container_samples=(self.container_a, self.container_b),
        )
        self.assertEqual(result.status, INDETERMINATE)


if __name__ == "__main__":
    unittest.main()
