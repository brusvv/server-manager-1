#!/usr/bin/env python3
"""Tests for conservative Linux mountinfo filesystem profile inspection."""
from __future__ import annotations

import unittest

import _loader  # noqa: F401
from nginx_linux_filesystem_profile import (
    INDETERMINATE, SUPPORTED, UNSUPPORTED,
    compare_filesystem_profiles, inspect_filesystem_profile, parse_mountinfo,
    resolve_mount,
)

class TestMountinfoParser(unittest.TestCase):
    def test_parses_standard_record(self):
        records = parse_mountinfo(
            "36 25 8:1 / /opt/nginx rw,relatime shared:1 - ext4 /dev/vda1 rw"
        )
        self.assertEqual(records[0].filesystem_type, "ext4")
        self.assertEqual(records[0].major_minor, "8:1")
        self.assertEqual(records[0].mountpoint, "/opt/nginx")

    def test_unescapes_mountpoint(self):
        records = parse_mountinfo(
            r"36 25 8:1 / /opt/nginx\040files rw - ext4 /dev/vda1 rw"
        )
        self.assertEqual(records[0].mountpoint, "/opt/nginx files")

    def test_rejects_missing_separator(self):
        with self.assertRaises(ValueError):
            parse_mountinfo("36 25 8:1 / / rw")

    def test_rejects_duplicate_mount_id(self):
        line = "36 25 8:1 / / rw - ext4 /dev/vda1 rw"
        with self.assertRaises(ValueError):
            parse_mountinfo(line + "\n" + line)

    def test_rejects_invalid_device_number(self):
        with self.assertRaises(ValueError):
            parse_mountinfo("36 25 x:y / / rw - ext4 /dev/vda1 rw")


class TestFilesystemProfile(unittest.TestCase):
    def setUp(self):
        self.mounts = (
            "1 0 8:1 / / rw - ext4 /dev/vda1 rw\n"
            "36 1 8:1 / /opt/nginx rw - ext4 /dev/vda1 rw"
        )

    def test_resolves_most_specific_mountpoint(self):
        record = resolve_mount("/opt/nginx/stream.d/a.conf", parse_mountinfo(self.mounts))
        self.assertEqual(record.mount_id, 36)

    def test_ext4_is_supported(self):
        result = inspect_filesystem_profile("/opt/nginx/a.conf", self.mounts)
        self.assertEqual(result.status, SUPPORTED)
        self.assertEqual(result.filesystem_type, "ext4")

    def test_xfs_is_supported(self):
        result = inspect_filesystem_profile(
            "/srv/a.conf", "40 1 253:0 / /srv rw - xfs /dev/mapper/data rw"
        )
        self.assertEqual(result.status, SUPPORTED)

    def test_overlay_is_indeterminate(self):
        result = inspect_filesystem_profile(
            "/etc/nginx/a.conf", "40 1 0:42 / / rw - overlay overlay rw,lowerdir=/lower"
        )
        self.assertEqual(result.status, INDETERMINATE)
        self.assertIn("xino", result.diagnostics[0])

    def test_nfs_is_unsupported(self):
        result = inspect_filesystem_profile(
            "/mnt/share/a.conf", "40 1 0:55 / /mnt/share rw - nfs4 server:/export rw"
        )
        self.assertEqual(result.status, UNSUPPORTED)

    def test_unknown_filesystem_is_indeterminate(self):
        result = inspect_filesystem_profile(
            "/mnt/a", "40 1 0:55 / /mnt rw - strangefs source rw"
        )
        self.assertEqual(result.status, INDETERMINATE)

    def test_idmapped_mount_is_indeterminate(self):
        result = inspect_filesystem_profile(
            "/srv/a", "40 1 8:1 / /srv rw idmapped - ext4 /dev/vda1 rw"
        )
        self.assertEqual(result.status, INDETERMINATE)

    def test_bad_path_is_indeterminate(self):
        result = inspect_filesystem_profile("../etc/a", self.mounts)
        self.assertEqual(result.status, INDETERMINATE)

    def test_profiles_require_same_device_and_type(self):
        host = inspect_filesystem_profile("/opt/nginx/a", self.mounts)
        other = inspect_filesystem_profile(
            "/srv/a", "40 1 8:2 / /srv rw - ext4 /dev/vdb1 rw"
        )
        self.assertEqual(compare_filesystem_profiles(host, other).status, INDETERMINATE)

    def test_matching_profiles_are_supported(self):
        host = inspect_filesystem_profile("/opt/nginx/a", self.mounts)
        container = inspect_filesystem_profile(
            "/etc/nginx/a", "41 1 8:1 / /etc/nginx rw - ext4 /dev/vda1 rw"
        )
        self.assertEqual(compare_filesystem_profiles(host, container).status, SUPPORTED)

    def test_unsupported_side_never_passes(self):
        host = inspect_filesystem_profile("/opt/nginx/a", self.mounts)
        overlay = inspect_filesystem_profile(
            "/etc/nginx/a", "41 1 0:42 / /etc/nginx rw - overlay overlay rw"
        )
        self.assertEqual(compare_filesystem_profiles(host, overlay).status, INDETERMINATE)


if __name__ == "__main__":
    unittest.main()
