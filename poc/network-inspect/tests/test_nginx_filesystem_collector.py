#!/usr/bin/env python3
"""Linux filesystem collector tests using isolated temporary paths."""
from __future__ import annotations

import os
import tempfile
import unittest

import _loader  # noqa: F401
from nginx_filesystem_collector import collect_path_evidence


@unittest.skipUnless(
    hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_PATH")
    and os.stat in getattr(os, "supports_dir_fd", set()),
    "requires Linux/POSIX descriptor-relative no-follow operations",
)
class TestFilesystemCollector(unittest.TestCase):
    def test_collects_regular_file_and_complete_chain(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, "stream.conf")
            with open(target, "w", encoding="utf-8") as handle:
                handle.write("stream {}")
            result = collect_path_evidence(
                target, reject_group_world_writable=False
            )
            self.assertTrue(result.valid, result.diagnostics)
            self.assertEqual(result.inspection.path, target)
            self.assertEqual(result.inspection.components[-1].kind, "regular")
            self.assertFalse(result.inspection.components[-1].is_symlink)
            self.assertEqual(len(result.mount_ids), len(result.inspection.components))
            self.assertTrue(all(isinstance(value, int) and value > 0 for value in result.mount_ids))

    def test_leaf_symlink_is_rejected_without_following(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, "real.conf")
            link = os.path.join(directory, "stream.conf")
            with open(target, "w", encoding="utf-8") as handle:
                handle.write("stream {}")
            os.symlink(target, link)
            result = collect_path_evidence(
                link, reject_group_world_writable=False
            )
            self.assertFalse(result.valid)
            self.assertTrue(
                any("filesystem evidence collection failed closed" in item
                    or "is a symlink" in item for item in result.diagnostics)
            )

    def test_parent_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            real_dir = os.path.join(directory, "real")
            os.mkdir(real_dir)
            target = os.path.join(real_dir, "stream.conf")
            with open(target, "w", encoding="utf-8") as handle:
                handle.write("stream {}")
            link_dir = os.path.join(directory, "linked")
            os.symlink(real_dir, link_dir)
            link_target = os.path.join(link_dir, "stream.conf")
            result = collect_path_evidence(
                link_target, reject_group_world_writable=False
            )
            self.assertFalse(result.valid)
            self.assertTrue(result.diagnostics)

    def test_missing_target_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            result = collect_path_evidence(
                os.path.join(directory, "missing.conf"),
                reject_group_world_writable=False,
            )
            self.assertFalse(result.valid)
            self.assertIsNone(result.inspection)

    def test_directory_target_is_not_accepted_as_file(self):
        with tempfile.TemporaryDirectory() as directory:
            result = collect_path_evidence(
                directory + "/.", reject_group_world_writable=False
            )
            self.assertFalse(result.valid)

    def test_expected_leaf_owner_is_enforced(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, "stream.conf")
            with open(target, "w", encoding="utf-8") as handle:
                handle.write("stream {}")
            result = collect_path_evidence(
                target,
                expected_uid=os.getuid() + 1,
                reject_group_world_writable=False,
            )
            self.assertFalse(result.valid)
            self.assertTrue(any("owner UID" in item for item in result.diagnostics))


if __name__ == "__main__":
    unittest.main()
