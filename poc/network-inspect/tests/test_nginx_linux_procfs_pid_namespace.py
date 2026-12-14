#!/usr/bin/env python3
"""Tests for exact procfs-to-collector PID namespace binding."""
from __future__ import annotations

import os
import tempfile
import unittest

import _loader  # noqa: F401
from nginx_linux_procfs_pid_namespace import (
    ProcfsPidNamespaceError,
    probe_procfs_pid_namespace,
)


class TestProcfsPidNamespace(unittest.TestCase):
    @unittest.skipUnless(
        os.path.isdir("/proc") and os.path.exists("/proc/self/ns/pid"),
        "Linux procfs PID namespace support is required",
    )
    def test_accepts_current_procfs_namespace(self):
        result = probe_procfs_pid_namespace()
        self.assertEqual(result.collector_pid, os.getpid())
        self.assertEqual(result.procfs_self_pid, os.getpid())
        self.assertGreater(result.namespace_inode, 0)

    def _fake_proc(self, *, self_pid=123, nspid="123"):
        temporary = tempfile.TemporaryDirectory()
        root = temporary.name
        os.mkdir(os.path.join(root, "123"))
        os.mkdir(os.path.join(root, "123", "ns"))
        with open(os.path.join(root, "123", "ns", "pid"), "wb") as handle:
            handle.write(b"namespace")
        with open(os.path.join(root, "123", "status"), "w", encoding="ascii") as handle:
            handle.write(f"Name:\ttest\nNSpid:\t{nspid}\n")
        os.symlink(str(self_pid), os.path.join(root, "self"))
        return temporary, root

    def test_accepts_matching_synthetic_procfs_view(self):
        temporary, root = self._fake_proc()
        try:
            result = probe_procfs_pid_namespace(root, collector_pid=123)
            self.assertEqual(result.collector_pid, 123)
            self.assertEqual(result.namespace_inode, os.stat(os.path.join(root, "123", "ns", "pid")).st_ino)
        finally:
            temporary.cleanup()

    def test_rejects_procfs_self_pid_mismatch(self):
        temporary, root = self._fake_proc(self_pid=456)
        try:
            with self.assertRaisesRegex(ProcfsPidNamespaceError, "self PID"):
                probe_procfs_pid_namespace(root, collector_pid=123)
        finally:
            temporary.cleanup()

    def test_rejects_nested_nspid_hierarchy(self):
        temporary, root = self._fake_proc(nspid="456 123")
        try:
            with self.assertRaisesRegex(ProcfsPidNamespaceError, "differs from the collector"):
                probe_procfs_pid_namespace(root, collector_pid=123)
        finally:
            temporary.cleanup()

    def test_rejects_missing_nspid(self):
        temporary, root = self._fake_proc(nspid="")
        try:
            with self.assertRaises(ProcfsPidNamespaceError):
                probe_procfs_pid_namespace(root, collector_pid=123)
        finally:
            temporary.cleanup()

    def test_rejects_duplicate_nspid_records(self):
        temporary, root = self._fake_proc()
        try:
            with open(os.path.join(root, "123", "status"), "a", encoding="ascii") as handle:
                handle.write("NSpid:\t123\n")
            with self.assertRaisesRegex(ProcfsPidNamespaceError, "exactly one"):
                probe_procfs_pid_namespace(root, collector_pid=123)
        finally:
            temporary.cleanup()

    def test_rejects_self_link_drift(self):
        temporary, root = self._fake_proc()
        try:
            reads = iter(("123", "124"))
            with self.assertRaisesRegex(ProcfsPidNamespaceError, "changed"):
                probe_procfs_pid_namespace(
                    root, collector_pid=123,
                    readlink_fn=lambda _path, dir_fd=None: next(reads),
                )
        finally:
            temporary.cleanup()

    def test_rejects_symlink_proc_root(self):
        temporary, root = self._fake_proc()
        alias = root + "-alias"
        os.symlink(root, alias)
        try:
            with self.assertRaises(ProcfsPidNamespaceError):
                probe_procfs_pid_namespace(alias, collector_pid=123)
        finally:
            os.unlink(alias)
            temporary.cleanup()

    def test_rejects_invalid_pid_and_proc_root(self):
        for pid in (0, -1, True, "123"):
            with self.subTest(pid=pid), self.assertRaises(ProcfsPidNamespaceError):
                probe_procfs_pid_namespace("/proc", collector_pid=pid)
        for root in ("/", "/proc/../proc", "relative"):
            with self.subTest(root=root), self.assertRaises(ProcfsPidNamespaceError):
                probe_procfs_pid_namespace(root, collector_pid=123)


if __name__ == "__main__":
    unittest.main()
