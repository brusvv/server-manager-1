#!/usr/bin/env python3
"""Tests for the read-only NGINX runtime preflight orchestrator."""

from __future__ import annotations

import unittest

import _loader  # noqa: F401
from nginx_runtime_preflight import BLOCKED, SAFE_TO_CONSIDER, inspect_runtime_preflight
from nginx_filesystem_inspector import inspect_path_evidence


HOST = "/srv/server-manager/stream.conf"
RUNTIME = "/etc/nginx/server-manager/stream.conf"
ROOT = "/etc/nginx/nginx.conf"
CONTAINER = "0123456789abcdef"
CANDIDATE = "server { listen 127.0.0.1:443; }"


def _mounts():
    return [{
        "Type": "bind",
        "Source": "/srv/server-manager",
        "Destination": "/etc/nginx/server-manager",
        "RW": True,
    }]


def _dump(root=ROOT, include=RUNTIME):
    return (
        f"# configuration file {root}:\n"
        "events {}\n"
        "stream {\n"
        f"  include {include};\n"
        f"# configuration file {include}:\n"
        "server { listen 127.0.0.1:443; }\n"
        "}\n"
    )


def _filesystem(path=RUNTIME):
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
            "inode": index + 10,
            "is_symlink": False,
        })
    return inspect_path_evidence(path, observations)


def _inspect(**overrides):
    args = {
        "actual_container_id": CONTAINER,
        "expected_container_id": CONTAINER,
        "mounts": _mounts(),
        "nginx_test_exit_code": 0,
        "nginx_test_stdout": _dump(),
        "expected_host_include_path": HOST,
        "expected_runtime_include_path": RUNTIME,
        "expected_root_config_path": ROOT,
        "candidate_include": CANDIDATE,
        "container_filesystem_inspection": _filesystem(),
    }
    args.update(overrides)
    return inspect_runtime_preflight(**args)


class TestRuntimePreflight(unittest.TestCase):
    def test_complete_matching_evidence_is_safe_to_consider(self):
        result = _inspect()
        self.assertEqual(result.status, SAFE_TO_CONSIDER)
        self.assertTrue(result.valid)
        self.assertEqual(result.container_id, CONTAINER)
        self.assertIsNotNone(result.mapping)
        self.assertIsNotNone(result.nginx_inspection)
        self.assertEqual(result.diagnostics, ())

    def test_missing_filesystem_evidence_blocks(self):
        result = _inspect(container_filesystem_inspection=None)
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("filesystem inspection is required" in x for x in result.diagnostics))

    def test_filesystem_evidence_for_different_path_blocks(self):
        result = _inspect(container_filesystem_inspection=_filesystem("/etc/nginx/other.conf"))
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("does not match expected runtime include path" in x for x in result.diagnostics))

    def test_invalid_filesystem_evidence_blocks(self):
        invalid = inspect_path_evidence(RUNTIME, [])
        result = _inspect(container_filesystem_inspection=invalid)
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("container filesystem:" in x for x in result.diagnostics))

    def test_existing_managed_listener_does_not_collide_with_replacement(self):
        result = _inspect()
        self.assertEqual(result.status, SAFE_TO_CONSIDER)
        self.assertIsNotNone(result.conflict_inspection)
        self.assertTrue(result.conflict_inspection.valid)

    def test_listener_from_another_active_source_blocks(self):
        dump = _dump().replace(
            "server { listen 127.0.0.1:443; }\n",
            "server { listen 127.0.0.1:443; }\n"
            "# configuration file /etc/nginx/other-stream.conf:\n"
            "server { listen 203.0.113.10:8443; }\n"
        )
        result = _inspect(
            nginx_test_stdout=dump,
            candidate_include="server { listen 203.0.113.10:8443; }",
        )
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("listen collision" in x for x in result.diagnostics))

    def test_missing_candidate_blocks(self):
        result = _inspect(candidate_include="")
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("candidate include" in x for x in result.diagnostics))

    def test_missing_actual_container_id_blocks(self):
        result = _inspect(actual_container_id="")
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("actual container ID is missing" in x for x in result.diagnostics))

    def test_container_id_mismatch_blocks(self):
        result = _inspect(actual_container_id="fedcba9876543210")
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("does not match" in x for x in result.diagnostics))

    def test_missing_expected_container_id_blocks(self):
        result = _inspect(expected_container_id=None)
        self.assertEqual(result.status, BLOCKED)

    def test_nonzero_nginx_exit_blocks_without_parsing_stdout(self):
        result = _inspect(nginx_test_exit_code=1)
        self.assertEqual(result.status, BLOCKED)
        self.assertIsNone(result.nginx_inspection)
        self.assertTrue(any("command failed" in x for x in result.diagnostics))

    def test_successful_nginx_command_with_empty_stdout_blocks(self):
        result = _inspect(nginx_test_stdout="  ")
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("empty stdout" in x for x in result.diagnostics))

    def test_invalid_mount_mapping_blocks(self):
        result = _inspect(mounts=[])
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("mount mapping:" in x for x in result.diagnostics))

    def test_include_declared_by_unexpected_config_blocks(self):
        result = _inspect(nginx_test_stdout=_dump(root="/etc/nginx/other.conf"))
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("not expected root config" in x for x in result.diagnostics))

    def test_invalid_dump_topology_blocks(self):
        result = _inspect(nginx_test_stdout=_dump().replace("stream {", "http {"))
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("nginx -T inspection:" in x for x in result.diagnostics))

    def test_expected_root_config_must_be_normalized_absolute_path(self):
        result = _inspect(expected_root_config_path="etc/nginx/nginx.conf")
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("expected root config path" in x for x in result.diagnostics))

    def test_boolean_exit_code_is_not_accepted_as_integer(self):
        result = _inspect(nginx_test_exit_code=False)
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("exit code must be an integer" in x for x in result.diagnostics))

    def test_all_independent_failures_are_reported(self):
        result = _inspect(
            actual_container_id="wrong",
            mounts=[],
            nginx_test_exit_code=2,
        )
        self.assertEqual(result.status, BLOCKED)
        self.assertGreaterEqual(len(result.diagnostics), 3)


if __name__ == "__main__":
    unittest.main()
