#!/usr/bin/env python3
"""Tests for bounded host /proc/self/mountinfo acquisition."""
from __future__ import annotations

import os
import stat
import unittest
from unittest import mock
from types import SimpleNamespace

import _loader  # noqa: F401
from nginx_linux_mountinfo_collector import (
    HOST_MOUNTINFO_PATH,
    MAX_MOUNTINFO_BYTES,
    read_host_mountinfo,
    read_host_mountinfo_snapshot,
)


class FakeOS:
    O_RDONLY = os.O_RDONLY
    O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
    O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)

    def __init__(self, payload, *, mode=None):
        self.payload = payload
        self.mode = stat.S_IFREG if mode is None else mode
        self.offset = 0
        self.opened = []
        self.closed = []

    def open(self, path, flags):
        self.opened.append((path, flags))
        return 17

    def fstat(self, descriptor):
        return SimpleNamespace(st_mode=self.mode)

    def read(self, descriptor, amount):
        chunk = self.payload[self.offset:self.offset + amount]
        self.offset += len(chunk)
        return chunk

    def close(self, descriptor):
        self.closed.append(descriptor)


class TestHostMountinfoCollector(unittest.TestCase):
    def test_snapshot_binds_mountinfo_to_stable_namespace_identity(self):
        class SnapshotOS(FakeOS):
            def __init__(self):
                super().__init__(b"unused")
                self.identities = [SimpleNamespace(st_dev=8, st_ino=4026531840)] * 2
            def stat(self, path):
                self.asserted_path = path
                return self.identities.pop(0)
        api = SnapshotOS()
        payload = "1 0 8:1 / / rw - ext4 /dev/sda1 rw\\n"
        with mock.patch("nginx_linux_mountinfo_collector.read_host_mountinfo", return_value=payload):
            snapshot = read_host_mountinfo_snapshot(os_api=api)
        self.assertEqual((snapshot.namespace_device, snapshot.namespace_inode), (8, 4026531840))
        self.assertEqual(snapshot.mountinfo_text, payload)
        self.assertEqual(api.asserted_path, "/proc/self/ns/mnt")

    def test_snapshot_rejects_namespace_identity_drift(self):
        class SnapshotOS(FakeOS):
            def __init__(self):
                super().__init__(b"unused")
                self.identities = [SimpleNamespace(st_dev=8, st_ino=4026531840), SimpleNamespace(st_dev=8, st_ino=4026531841)]
            def stat(self, path):
                return self.identities.pop(0)
        with mock.patch("nginx_linux_mountinfo_collector.read_host_mountinfo", return_value="1 0 8:1 / / rw - ext4 /dev/sda1 rw"):
            with self.assertRaisesRegex(OSError, "namespace changed"):
                read_host_mountinfo_snapshot(os_api=SnapshotOS())

    def test_reads_fixed_proc_path_and_closes_descriptor(self):
        payload = b"1 0 8:1 / / rw - ext4 /dev/sda1 rw\n"
        api = FakeOS(payload)
        self.assertEqual(read_host_mountinfo(os_api=api), payload.decode())
        self.assertEqual(api.opened[0][0], HOST_MOUNTINFO_PATH)
        self.assertEqual(api.closed, [17])

    def test_rejects_empty_mountinfo(self):
        api = FakeOS(b"")
        with self.assertRaises(OSError):
            read_host_mountinfo(os_api=api)
        self.assertEqual(api.closed, [17])

    def test_rejects_oversized_mountinfo(self):
        api = FakeOS(b"x" * (MAX_MOUNTINFO_BYTES + 1))
        with self.assertRaisesRegex(OSError, "size limit"):
            read_host_mountinfo(os_api=api)
        self.assertEqual(api.closed, [17])

    def test_rejects_invalid_utf8(self):
        api = FakeOS(b"\xff")
        with self.assertRaisesRegex(OSError, "UTF-8"):
            read_host_mountinfo(os_api=api)
        self.assertEqual(api.closed, [17])

    def test_rejects_non_regular_proc_file(self):
        api = FakeOS(b"data", mode=stat.S_IFIFO)
        with self.assertRaisesRegex(OSError, "regular proc file"):
            read_host_mountinfo(os_api=api)
        self.assertEqual(api.closed, [17])

    def test_rejects_nul_bytes(self):
        api = FakeOS(b"1 0 8:1 / / rw - ext4 /dev/sda1 rw\x00")
        with self.assertRaisesRegex(OSError, "NUL"):
            read_host_mountinfo(os_api=api)
        self.assertEqual(api.closed, [17])


if __name__ == "__main__":
    unittest.main()
