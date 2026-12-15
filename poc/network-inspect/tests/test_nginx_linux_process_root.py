#!/usr/bin/env python3
"""Tests for the pinned Linux process-root handle."""
from __future__ import annotations

import os
import subprocess
import sys
import unittest

import _loader  # noqa: F401
from nginx_linux_process_root import ProcessRootError, open_process_root_handle


class TestProcessRootHandle(unittest.TestCase):
    @unittest.skipUnless(
        hasattr(os, "pidfd_open") and hasattr(os, "O_PATH") and os.path.isdir("/proc"),
        "Linux pidfd/procfs support is required",
    )
    def test_opens_and_revalidates_current_process_root(self):
        handle = open_process_root_handle(os.getpid())
        try:
            self.assertEqual(handle.pid, os.getpid())
            self.assertGreater(handle.start_time_ticks, 0)
            self.assertGreater(handle.mount_namespace_identity[1], 0)
            self.assertGreater(handle.root_identity[1], 0)
            self.assertTrue(os.path.isdir(f"/proc/self/fd/{handle.root_fd}"))
            self.assertTrue(handle.revalidate())
        finally:
            handle.close()
        self.assertTrue(handle.closed)

    @unittest.skipUnless(hasattr(os, "pidfd_open"), "Linux pidfd support is required")
    def test_rejects_non_positive_and_boolean_pid(self):
        for value in (0, -1, True, "123"):
            with self.subTest(value=value), self.assertRaises(ProcessRootError):
                open_process_root_handle(value)

    @unittest.skipUnless(hasattr(os, "pidfd_open"), "Linux pidfd support is required")
    def test_rejects_process_that_exits_during_acquisition(self):
        checks = iter((True, False))
        with self.assertRaisesRegex(ProcessRootError, "exited while opening its procfs directory"):
            open_process_root_handle(
                os.getpid(), pidfd_alive_fn=lambda _fd: next(checks)
            )

    @unittest.skipUnless(hasattr(os, "pidfd_open"), "Linux pidfd support is required")
    def test_rejects_process_that_exits_during_revalidation(self):
        checks = iter((True, True, True, True, False))
        with self.assertRaisesRegex(ProcessRootError, "exited during identity revalidation"):
            open_process_root_handle(
                os.getpid(), pidfd_alive_fn=lambda _fd: next(checks)
            )

    @unittest.skipUnless(
        hasattr(os, "pidfd_open") and hasattr(os, "O_PATH") and os.path.isdir("/proc"),
        "Linux pidfd/procfs support is required",
    )
    def test_real_child_exit_short_circuits_before_procfs_revalidation(self):
        class TrackingOS:
            def __init__(self):
                self.revalidation_opens = []

            def __getattr__(self, name):
                return getattr(os, name)

            def open(self, path, flags, *args, **kwargs):
                if path in ("stat", "ns/mnt", "root"):
                    self.revalidation_opens.append(path)
                return os.open(path, flags, *args, **kwargs)

        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"]
        )
        tracking_os = TrackingOS()
        handle = None
        try:
            handle = open_process_root_handle(child.pid, os_api=tracking_os)
            # Ignore the procfs reads performed during acquisition and its
            # initial full revalidation. The next call must stop at pidfd.
            tracking_os.revalidation_opens.clear()
            child.terminate()
            child.wait(timeout=10)
            with self.assertRaisesRegex(
                ProcessRootError, "target process exited while evidence was collected"
            ):
                handle.revalidate()
            self.assertEqual(tracking_os.revalidation_opens, [])
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)
            if handle is not None:
                handle.close()


    @unittest.skipUnless(
        hasattr(os, "pidfd_open") and hasattr(os, "O_PATH") and os.path.isdir("/proc"),
        "Linux pidfd/procfs support is required",
    )
    def test_dead_pinned_pidfd_short_circuits_before_procfs_revalidation(self):
        class TrackingOS:
            def __init__(self):
                self.revalidation_opens = []

            def __getattr__(self, name):
                return getattr(os, name)

            def open(self, path, flags, *args, **kwargs):
                if path in ("stat", "ns/mnt", "root"):
                    self.revalidation_opens.append(path)
                return os.open(path, flags, *args, **kwargs)

        alive = [True]
        tracking_os = TrackingOS()
        handle = open_process_root_handle(
            os.getpid(),
            os_api=tracking_os,
            pidfd_alive_fn=lambda _fd: alive[0],
        )
        try:
            # Acquisition includes a full revalidation; observe only the next call.
            tracking_os.revalidation_opens.clear()
            alive[0] = False
            with self.assertRaisesRegex(
                ProcessRootError, "target process exited while evidence was collected"
            ):
                handle.revalidate()
            # Even if the numeric PID were now occupied by another task, a dead
            # original pidfd must stop us before consulting any procfs identity.
            self.assertEqual(tracking_os.revalidation_opens, [])
        finally:
            handle.close()


    @unittest.skipUnless(
        hasattr(os, "pidfd_open") and hasattr(os, "O_PATH") and os.path.isdir("/proc"),
        "Linux pidfd/procfs support is required",
    )
    def test_revalidation_rejects_changed_start_time_on_pinned_proc_fd(self):
        class TrackingOS:
            def __init__(self):
                self.stat_fds = set()
                self.alter_start_time = False

            def __getattr__(self, name):
                return getattr(os, name)

            def open(self, path, flags, *args, **kwargs):
                descriptor = os.open(path, flags, *args, **kwargs)
                if path == "stat":
                    self.stat_fds.add(descriptor)
                return descriptor

            def read(self, descriptor, size):
                payload = os.read(descriptor, size)
                if self.alter_start_time and descriptor in self.stat_fds:
                    text = payload.decode("ascii")
                    close = text.rfind(")")
                    fields = text[close + 1:].split()
                    fields[19] = str(int(fields[19]) + 1)
                    payload = (text[:close + 1] + " " + " ".join(fields)).encode("ascii")
                return payload

            def close(self, descriptor):
                self.stat_fds.discard(descriptor)
                return os.close(descriptor)

        tracking_os = TrackingOS()
        handle = open_process_root_handle(os.getpid(), os_api=tracking_os)
        try:
            tracking_os.alter_start_time = True
            with self.assertRaisesRegex(
                ProcessRootError, "target process start-time identity changed"
            ):
                handle.revalidate()
        finally:
            handle.close()


    def test_rejects_missing_pidfd_without_numeric_pid_fallback(self):
        class NoPidfdOS:
            O_RDONLY = os.O_RDONLY
            O_DIRECTORY = os.O_DIRECTORY
            O_CLOEXEC = os.O_CLOEXEC
            O_NOFOLLOW = os.O_NOFOLLOW
            O_PATH = getattr(os, "O_PATH", 0)

        with self.assertRaisesRegex(ProcessRootError, "pidfd_open is unavailable"):
            open_process_root_handle(123, os_api=NoPidfdOS())

    @unittest.skipUnless(hasattr(os, "pidfd_open"), "Linux pidfd support is required")
    def test_rejects_unavailable_proc_root(self):
        with self.assertRaises(ProcessRootError):
            open_process_root_handle(os.getpid(), proc_root="/path/that/does/not/exist")

    @unittest.skipUnless(hasattr(os, "pidfd_open"), "Linux pidfd support is required")
    def test_close_is_idempotent_and_revalidation_after_close_fails(self):
        handle = open_process_root_handle(os.getpid())
        handle.close()
        handle.close()
        with self.assertRaisesRegex(ProcessRootError, "already closed"):
            handle.revalidate()


    @unittest.skipUnless(
        hasattr(os, "pidfd_open") and hasattr(os, "O_PATH") and os.path.isdir("/proc"),
        "Linux pidfd/procfs support is required",
    )
    def test_revalidation_never_reopens_numeric_pid_path(self):
        proc_path = f"/proc/{os.getpid()}"

        class TrackingOS:
            def __init__(self):
                self.numeric_proc_opens = []

            def __getattr__(self, name):
                return getattr(os, name)

            def open(self, path, flags, *args, **kwargs):
                if path == proc_path:
                    self.numeric_proc_opens.append(path)
                return os.open(path, flags, *args, **kwargs)

        tracking_os = TrackingOS()
        handle = open_process_root_handle(os.getpid(), os_api=tracking_os)
        try:
            self.assertEqual(tracking_os.numeric_proc_opens, [proc_path])
            self.assertTrue(handle.revalidate())
            self.assertTrue(handle.revalidate())
            # Revalidation must use the retained procfs directory FD and pidfd;
            # reopening /proc/<numeric-pid> could bind to a replacement task.
            self.assertEqual(tracking_os.numeric_proc_opens, [proc_path])
        finally:
            handle.close()


if __name__ == "__main__":
    unittest.main()