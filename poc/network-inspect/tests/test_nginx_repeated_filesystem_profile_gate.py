#!/usr/bin/env python3
"""Tests for repeated host/container filesystem-profile gating."""
from __future__ import annotations
import unittest
import _loader  # noqa: F401
from nginx_linux_filesystem_profile import INDETERMINATE, SUPPORTED, UNSUPPORTED, inspect_filesystem_profile
from nginx_repeated_filesystem_profile_gate import PROFILE_MISMATCHED, compare_repeated_filesystem_profiles

HOST = "/opt/nginx/managed.conf"
CONTAINER = "/etc/nginx/managed.conf"
HOST_MOUNT = "36 25 8:1 / /opt/nginx rw - ext4 /dev/vda1 rw"
CONTAINER_MOUNT = "41 1 8:1 / /etc/nginx rw - ext4 /dev/vda1 rw"

def profile(path, line):
    return inspect_filesystem_profile(path, line)

class TestRepeatedFilesystemProfileGate(unittest.TestCase):
    def _run_gate(self, host=None, container=None):
        return compare_repeated_filesystem_profiles(
            host_profiles=host or (profile(HOST, HOST_MOUNT), profile(HOST, HOST_MOUNT)),
            container_profiles=container or (profile(CONTAINER, CONTAINER_MOUNT), profile(CONTAINER, CONTAINER_MOUNT)),
            expected_host_path=HOST, expected_container_path=CONTAINER,
        )

    def test_requires_two_profiles_per_side(self):
        result = compare_repeated_filesystem_profiles(
            host_profiles=(profile(HOST, HOST_MOUNT),),
            container_profiles=(profile(CONTAINER, CONTAINER_MOUNT),) * 2,
            expected_host_path=HOST, expected_container_path=CONTAINER,
        )
        self.assertEqual(result.status, INDETERMINATE)

    def test_matching_ext4_profiles_pass_all_four_pairs(self):
        result = self._run_gate()
        self.assertEqual(result.status, SUPPORTED)
        self.assertEqual(len(result.cross_comparisons), 4)

    def test_matching_xfs_profiles_pass(self):
        host = profile(HOST, "36 25 253:0 / /opt/nginx rw - xfs /dev/mapper/data rw")
        container = profile(CONTAINER, "41 1 253:0 / /etc/nginx rw - xfs /dev/mapper/data rw")
        self.assertEqual(self._run_gate((host, host), (container, container)).status, SUPPORTED)

    def test_overlay_is_indeterminate(self):
        overlay = profile(CONTAINER, "41 1 0:42 / /etc/nginx rw - overlay overlay rw")
        result = self._run_gate(container=(overlay, overlay))
        self.assertEqual(result.status, INDETERMINATE)

    def test_known_unsupported_filesystem_blocks(self):
        nfs = profile(CONTAINER, "41 1 0:55 / /etc/nginx rw - nfs4 server:/export rw")
        self.assertEqual(self._run_gate(container=(nfs, nfs)).status, UNSUPPORTED)

    def test_unknown_filesystem_is_indeterminate(self):
        unknown = profile(CONTAINER, "41 1 0:55 / /etc/nginx rw - strangefs source rw")
        self.assertEqual(self._run_gate(container=(unknown, unknown)).status, INDETERMINATE)

    def test_cross_device_mismatch_blocks(self):
        other = profile(CONTAINER, "41 1 8:2 / /etc/nginx rw - ext4 /dev/vdb1 rw")
        self.assertEqual(self._run_gate(container=(other, other)).status, INDETERMINATE)

    def test_host_mountinfo_drift_blocks(self):
        second = profile(HOST, "37 25 8:1 / /opt/nginx rw - ext4 /dev/vda1 rw")
        self.assertEqual(self._run_gate(host=(profile(HOST, HOST_MOUNT), second)).status, PROFILE_MISMATCHED)

    def test_container_mountinfo_drift_blocks(self):
        second = profile(CONTAINER, "42 1 8:1 / /etc/nginx rw - ext4 /dev/vda1 rw")
        self.assertEqual(self._run_gate(container=(profile(CONTAINER, CONTAINER_MOUNT), second)).status, PROFILE_MISMATCHED)

    def test_wrong_path_blocks(self):
        wrong = profile("/etc/other.conf", CONTAINER_MOUNT)
        self.assertEqual(self._run_gate(container=(wrong, wrong)).status, INDETERMINATE)

    def test_filesystem_type_mismatch_blocks(self):
        xfs = profile(CONTAINER, "41 1 8:1 / /etc/nginx rw - xfs /dev/vda1 rw")
        result = self._run_gate(container=(xfs, xfs))
        self.assertEqual(result.status, INDETERMINATE)

if __name__ == "__main__":
    unittest.main()
