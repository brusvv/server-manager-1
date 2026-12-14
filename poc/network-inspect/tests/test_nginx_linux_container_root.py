#!/usr/bin/env python3
"""Tests for binding a pinned process root to same-session Engine evidence."""
from __future__ import annotations

import os
import unittest

import _loader  # noqa: F401
from nginx_linux_engine_session import (
    ContainerProcessIdentity, ContainerProcessRevalidationResult, EngineExecResult,
    VerifiedEngineSession,
)
from nginx_linux_container_root import open_verified_container_root


class FakeSession(VerifiedEngineSession):
    def __init__(self, *, mount_identity=None, reinspection_valid=True, reinspection_sequence=None):
        self.container_id = "a" * 64
        self.closed = False
        self.proc_root = "/proc"
        self.container_process_identity = ContainerProcessIdentity(
            self.container_id, True, os.getpid(), ()
        )
        current = mount_identity or self._current_mount_identity()
        self.mount_results = list(reinspection_sequence or [current] * 8)
        self.reinspection_valid = reinspection_valid
        self.reinspection_calls = 0

    @staticmethod
    def _current_mount_identity():
        metadata = os.stat("/proc/self/ns/mnt")
        return metadata.st_dev, metadata.st_ino

    def run_mount_namespace_identity(self):
        device, inode = self.mount_results.pop(0)
        return EngineExecResult(True, 0, f"{device} {inode}\n".encode(), b"", ())

    def reinspect_container_process(self):
        self.reinspection_calls += 1
        if self.reinspection_valid:
            return ContainerProcessRevalidationResult(True, self.container_process_identity, ())
        return ContainerProcessRevalidationResult(False, None, ("simulated inspect drift",))


@unittest.skipUnless(os.name == "posix" and hasattr(os, "pidfd_open"), "Linux pidfd support required")
class TestVerifiedContainerRoot(unittest.TestCase):
    def test_opens_root_after_mount_namespace_and_same_session_checks(self):
        session = FakeSession()
        result = open_verified_container_root(session)
        self.assertTrue(result.valid, result.diagnostics)
        self.assertIsNotNone(result.container_root)
        self.assertEqual(session.reinspection_calls, 1)
        checked = result.container_root.revalidate()
        self.assertTrue(checked.valid, checked.diagnostics)
        self.assertEqual(session.reinspection_calls, 2)
        result.container_root.close()

    def test_rejects_engine_process_mount_namespace_mismatch(self):
        device, inode = FakeSession._current_mount_identity()
        session = FakeSession(mount_identity=(device, inode + 1))
        result = open_verified_container_root(session)
        self.assertFalse(result.valid)
        self.assertIsNone(result.container_root)
        self.assertIn("mount namespace differs", result.diagnostics[0])
        self.assertEqual(session.reinspection_calls, 0)

    def test_rejects_same_session_reinspection_failure_and_closes_root(self):
        session = FakeSession(reinspection_valid=False)
        result = open_verified_container_root(session)
        self.assertFalse(result.valid)
        self.assertIsNone(result.container_root)
        self.assertIn("same-session container reinspection failed", result.diagnostics[0])

    def test_revalidation_closes_handle_on_mount_namespace_drift(self):
        device, inode = FakeSession._current_mount_identity()
        session = FakeSession(reinspection_sequence=[(device, inode)] * 3 + [(device, inode + 1)] * 5)
        result = open_verified_container_root(session)
        self.assertTrue(result.valid, result.diagnostics)
        checked = result.container_root.revalidate()
        self.assertFalse(checked.valid)
        self.assertTrue(result.container_root.closed)

    def test_revalidation_closes_handle_on_reinspection_drift(self):
        session = FakeSession()
        result = open_verified_container_root(session)
        self.assertTrue(result.valid, result.diagnostics)
        session.reinspection_valid = False
        checked = result.container_root.revalidate()
        self.assertFalse(checked.valid)
        self.assertTrue(result.container_root.closed)

    def test_rejects_closed_or_unverified_session(self):
        session = FakeSession()
        session.closed = True
        result = open_verified_container_root(session)
        self.assertFalse(result.valid)
        self.assertIsNone(result.container_root)


if __name__ == "__main__":
    unittest.main()
