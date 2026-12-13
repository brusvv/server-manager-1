#!/usr/bin/env python3
"""Tests for pure lstat-evidence validation."""
from __future__ import annotations
import unittest
import _loader  # noqa: F401
from nginx_filesystem_inspector import inspect_path_evidence

TARGET = "/srv/server-manager/stream.conf"

def _chain(**overrides):
    paths = ["/", "/srv", "/srv/server-manager", TARGET]
    rows = []
    for index, path in enumerate(paths):
        row = {
            "path": path,
            "kind": "regular" if index == 3 else "directory",
            "mode": 0o644 if index == 3 else 0o755,
            "uid": 0,
            "gid": 0,
            "device": 2049,
            "inode": 100 + index,
            "is_symlink": False,
        }
        rows.append(row)
    for index, fields in overrides.items():
        rows[int(index)].update(fields)
    return rows

class TestFilesystemInspector(unittest.TestCase):
    def test_complete_safe_chain_passes(self):
        result = inspect_path_evidence(TARGET, _chain())
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(len(result.components), 4)

    def test_symlink_in_leaf_is_rejected(self):
        result = inspect_path_evidence(TARGET, _chain(**{"3": {"is_symlink": True}}))
        self.assertFalse(result.valid)
        self.assertTrue(any("is a symlink" in item for item in result.diagnostics))

    def test_symlink_in_parent_is_rejected(self):
        result = inspect_path_evidence(TARGET, _chain(**{"2": {"is_symlink": True}}))
        self.assertFalse(result.valid)

    def test_non_directory_parent_is_rejected(self):
        result = inspect_path_evidence(TARGET, _chain(**{"1": {"kind": "regular"}}))
        self.assertFalse(result.valid)
        self.assertTrue(any("not a directory" in item for item in result.diagnostics))

    def test_non_regular_target_is_rejected(self):
        result = inspect_path_evidence(TARGET, _chain(**{"3": {"kind": "other"}}))
        self.assertFalse(result.valid)

    def test_group_writable_parent_is_rejected(self):
        result = inspect_path_evidence(TARGET, _chain(**{"2": {"mode": 0o775}}))
        self.assertFalse(result.valid)
        self.assertTrue(any("group- or world-writable" in item for item in result.diagnostics))

    def test_world_writable_target_is_rejected(self):
        result = inspect_path_evidence(TARGET, _chain(**{"3": {"mode": 0o666}}))
        self.assertFalse(result.valid)

    def test_owner_expectations_apply_to_leaf(self):
        result = inspect_path_evidence(TARGET, _chain(), expected_uid=1000, expected_gid=1000)
        self.assertFalse(result.valid)
        self.assertTrue(any("owner UID" in item for item in result.diagnostics))
        self.assertTrue(any("owner GID" in item for item in result.diagnostics))

    def test_matching_leaf_owner_passes(self):
        result = inspect_path_evidence(TARGET, _chain(), expected_uid=0, expected_gid=0)
        self.assertTrue(result.valid, result.diagnostics)

    def test_incomplete_chain_is_rejected(self):
        result = inspect_path_evidence(TARGET, _chain()[:-1])
        self.assertFalse(result.valid)

    def test_reordered_or_wrong_component_path_is_rejected(self):
        rows = _chain()
        rows[1]["path"] = "/var"
        result = inspect_path_evidence(TARGET, rows)
        self.assertFalse(result.valid)

    def test_malformed_numeric_and_boolean_fields_are_rejected(self):
        result = inspect_path_evidence(TARGET, _chain(**{"2": {"mode": True}}))
        self.assertFalse(result.valid)

    def test_invalid_path_forms_are_rejected(self):
        for path in ("relative/file", "/srv/../file", "/", "/srv//file", "/srv\\file"):
            with self.subTest(path=path):
                self.assertFalse(inspect_path_evidence(path, []).valid)

    def test_bad_policy_arguments_are_rejected(self):
        self.assertFalse(inspect_path_evidence(TARGET, _chain(), expected_uid=True).valid)
        self.assertFalse(inspect_path_evidence(TARGET, _chain(), reject_group_world_writable=1).valid)

    def test_group_world_write_policy_can_be_explicitly_disabled(self):
        result = inspect_path_evidence(
            TARGET, _chain(**{"2": {"mode": 0o777}}),
            reject_group_world_writable=False,
        )
        self.assertTrue(result.valid, result.diagnostics)

if __name__ == "__main__":
    unittest.main()
