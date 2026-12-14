#!/usr/bin/env python3
"""Tests for descriptor-relative traversal beneath a verified container root."""
from __future__ import annotations

import ctypes
import errno
import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import _loader  # noqa: F401
from nginx_linux_container_path import (
    ContainerPathTraversalError,
    _OpenHow,
    _openat2_syscall,
    collect_container_path_from_root,
)


def _path_flags():
    return os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC


class FakeContainerRoot:
    def __init__(self, root_path: str, *, revalidate_ok: bool = True):
        self.root_fd = os.open(root_path, _path_flags())
        metadata = os.fstat(self.root_fd)
        self.process_root = SimpleNamespace(
            root_fd=self.root_fd,
            root_identity=(metadata.st_dev, metadata.st_ino),
        )
        self.session = SimpleNamespace(
            proc_root="/proc",
            container_id="a" * 64,
        )
        self.closed = False
        self.revalidate_ok = revalidate_ok
        self.revalidation_calls = 0

    def revalidate(self):
        self.revalidation_calls += 1
        return SimpleNamespace(
            valid=self.revalidate_ok,
            diagnostics=() if self.revalidate_ok else ("simulated identity drift",),
        )

    def close(self):
        if not self.closed:
            self.closed = True
            os.close(self.root_fd)


@unittest.skipUnless(
    os.name == "posix" and hasattr(os, "O_PATH") and hasattr(os, "O_NOFOLLOW"),
    "Linux O_PATH/openat2 support required",
)
class TestContainerRootTraversal(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root_path = self.temporary.name
        os.mkdir(os.path.join(self.root_path, "etc"), 0o755)
        os.mkdir(os.path.join(self.root_path, "etc", "nginx"), 0o755)
        self.target_path = os.path.join(self.root_path, "etc", "nginx", "stream.conf")
        Path(self.target_path).write_text("stream {}\n", encoding="utf-8")
        os.chmod(self.target_path, 0o644)
        self.container_root = FakeContainerRoot(self.root_path)

    def tearDown(self):
        self.container_root.close()
        self.temporary.cleanup()

    def test_collects_regular_file_using_live_openat2_and_statx(self):
        result = collect_container_path_from_root(
            container_root=self.container_root,
            path="etc/nginx/stream.conf",
            reject_group_world_writable=True,
        )
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(result.container_id, "a" * 64)
        self.assertEqual(result.path, "/etc/nginx/stream.conf")
        self.assertIsNotNone(result.inspection)
        self.assertEqual(result.inspection.components[0].path, "/")
        self.assertEqual(result.inspection.components[-1].kind, "regular")
        self.assertEqual(len(result.inspection.components), 4)
        self.assertEqual(len(result.mount_ids), 4)
        self.assertEqual(len(result.unique_mount_ids), 4)
        self.assertTrue(all(value > 0 for value in result.mount_ids))
        self.assertTrue(all(value > 0 for value in result.unique_mount_ids))
        self.assertEqual(self.container_root.revalidation_calls, 3)

    def test_rejects_parent_symlink_without_following_it(self):
        real_dir = os.path.join(self.root_path, "real-nginx")
        os.mkdir(real_dir, 0o755)
        Path(os.path.join(real_dir, "stream.conf")).write_text("stream {}\n", encoding="utf-8")
        os.symlink(real_dir, os.path.join(self.root_path, "linked-nginx"))

        result = collect_container_path_from_root(
            container_root=self.container_root,
            path="linked-nginx/stream.conf",
            mount_id_reader=lambda _fd, _proc: 10,
            unique_mount_id_probe=lambda _fd: 20,
        )
        self.assertFalse(result.valid)
        self.assertIsNone(result.inspection)
        self.assertEqual(result.mount_ids, ())
        self.assertIn("failed closed", result.diagnostics[0])

    def test_rejects_symlink_leaf_without_following_it(self):
        target = os.path.join(self.root_path, "real.conf")
        Path(target).write_text("stream {}\n", encoding="utf-8")
        os.symlink(target, os.path.join(self.root_path, "link.conf"))

        result = collect_container_path_from_root(
            container_root=self.container_root,
            path="link.conf",
            mount_id_reader=lambda _fd, _proc: 10,
            unique_mount_id_probe=lambda _fd: 20,
        )
        self.assertFalse(result.valid)
        self.assertIsNone(result.inspection)
        self.assertIn("symlink", result.diagnostics[0])

    def test_default_mount_id_reader_accepts_keyword_only_proc_root(self):
        result = collect_container_path_from_root(
            container_root=self.container_root,
            path="etc/nginx/stream.conf",
            unique_mount_id_probe=lambda _fd: 222,
        )
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(len(result.mount_ids), 4)

    def test_rejects_parent_escape_and_absolute_paths_before_openat2(self):
        calls = []

        def forbidden_open(*args):
            calls.append(args)
            raise AssertionError("openat2 must not run for invalid input")

        for path in ("../etc/passwd", "etc/../../host", "/etc/passwd", "etc//nginx", "etc/./nginx", ""):
            with self.subTest(path=path):
                result = collect_container_path_from_root(
                    container_root=self.container_root,
                    path=path,
                    openat2_fn=forbidden_open,
                )
                self.assertFalse(result.valid)
                self.assertIsNone(result.inspection)
        self.assertEqual(calls, [])

    def test_rejects_procfs_magic_link(self):
        proc_fd = os.open("/proc", _path_flags())
        try:
            metadata = os.fstat(proc_fd)
            proc_root = FakeContainerRoot.__new__(FakeContainerRoot)
            proc_root.root_fd = proc_fd
            proc_root.process_root = SimpleNamespace(
                root_fd=proc_fd,
                root_identity=(metadata.st_dev, metadata.st_ino),
            )
            proc_root.session = SimpleNamespace(proc_root="/proc", container_id="b" * 64)
            proc_root.closed = False
            proc_root.revalidation_calls = 0
            proc_root.revalidate = lambda: (
                setattr(proc_root, "revalidation_calls", proc_root.revalidation_calls + 1)
                or SimpleNamespace(valid=True, diagnostics=())
            )

            result = collect_container_path_from_root(
                container_root=proc_root,
                path="self/fd/0",
                mount_id_reader=lambda _fd, _proc: 10,
                unique_mount_id_probe=lambda _fd: 20,
            )
            self.assertFalse(result.valid)
            self.assertIsNone(result.inspection)
            self.assertIn("failed closed", result.diagnostics[0])
        finally:
            os.close(proc_fd)

    def test_records_mount_boundary_instead_of_silently_discarding_it(self):
        mounted = os.path.join(self.root_path, "mounted")
        os.mkdir(mounted, 0o755)
        Path(os.path.join(mounted, "stream.conf")).write_text("stream {}\n", encoding="utf-8")

        def mount_id(fd, _proc_root):
            target = os.readlink(f"/proc/self/fd/{fd}")
            return 200 if "/mounted" in target else 100

        def unique_mount_id(fd):
            target = os.readlink(f"/proc/self/fd/{fd}")
            return 2000 if "/mounted" in target else 1000

        result = collect_container_path_from_root(
            container_root=self.container_root,
            path="mounted/stream.conf",
            mount_id_reader=mount_id,
            unique_mount_id_probe=unique_mount_id,
            reject_group_world_writable=True,
        )
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(len(result.mount_boundaries), 1)
        boundary = result.mount_boundaries[0]
        self.assertEqual(boundary.parent_path, "/")
        self.assertEqual(boundary.component_path, "/mounted")
        self.assertEqual(boundary.parent_mount_id, 100)
        self.assertEqual(boundary.component_mount_id, 200)
        self.assertEqual(boundary.parent_unique_mount_id, 1000)
        self.assertEqual(boundary.component_unique_mount_id, 2000)

    def test_rejects_path_replacement_between_the_two_walks(self):
        target_inode = os.stat(self.target_path, follow_symlinks=False).st_ino
        replaced = False

        def unique_probe(fd):
            nonlocal replaced
            if os.fstat(fd).st_ino == target_inode and not replaced:
                os.replace(self.target_path, self.target_path + ".old")
                Path(self.target_path).write_text("replacement {}\n", encoding="utf-8")
                replaced = True
            return 999

        result = collect_container_path_from_root(
            container_root=self.container_root,
            path="etc/nginx/stream.conf",
            mount_id_reader=lambda _fd, _proc: 111,
            unique_mount_id_probe=unique_probe,
        )
        self.assertTrue(replaced)
        self.assertFalse(result.valid)
        self.assertIsNone(result.inspection)
        self.assertIn("changed between", result.diagnostics[0])

    def test_rejects_unavailable_openat2_without_fallback(self):
        calls = []

        def unavailable(*_args):
            calls.append(1)
            raise OSError(errno.ENOSYS, "openat2 unavailable")

        result = collect_container_path_from_root(
            container_root=self.container_root,
            path="etc/nginx/stream.conf",
            openat2_fn=unavailable,
            mount_id_reader=lambda _fd, _proc: 111,
            unique_mount_id_probe=lambda _fd: 222,
        )
        self.assertFalse(result.valid)
        self.assertIsNone(result.inspection)
        self.assertEqual(len(calls), 1)
        self.assertIn("openat2 unavailable", result.diagnostics[0])

    def test_fails_closed_when_unique_mount_id_is_unavailable(self):
        def unavailable(_fd):
            raise OSError(errno.EOPNOTSUPP, "STATX_MNT_ID_UNIQUE unavailable")

        result = collect_container_path_from_root(
            container_root=self.container_root,
            path="etc/nginx/stream.conf",
            mount_id_reader=lambda _fd, _proc: 111,
            unique_mount_id_probe=unavailable,
        )
        self.assertFalse(result.valid)
        self.assertIsNone(result.inspection)
        self.assertIn("STATX_MNT_ID_UNIQUE unavailable", result.diagnostics[0])

    def test_rejects_root_identity_drift_before_traversal(self):
        self.container_root.process_root = SimpleNamespace(
            root_fd=self.container_root.root_fd,
            root_identity=(0, 1),
        )
        result = collect_container_path_from_root(
            container_root=self.container_root,
            path="etc/nginx/stream.conf",
            mount_id_reader=lambda _fd, _proc: 111,
            unique_mount_id_probe=lambda _fd: 222,
        )
        self.assertFalse(result.valid)
        self.assertIsNone(result.inspection)
        self.assertIn("identity differs", result.diagnostics[0])

    def test_revalidates_root_before_and_after_collection(self):
        result = collect_container_path_from_root(
            container_root=self.container_root,
            path="etc/nginx/stream.conf",
            mount_id_reader=lambda _fd, _proc: 111,
            unique_mount_id_probe=lambda _fd: 222,
        )
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(self.container_root.revalidation_calls, 3)


class TestOpenat2SyscallContract(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "POSIX required")
    def test_sets_beneath_no_symlinks_and_no_magiclinks(self):
        observed = {}

        def fake_syscall(number, directory_fd, pathname, how_pointer, size):
            observed["number"] = int(number.value)
            observed["directory_fd"] = int(directory_fd.value)
            observed["pathname"] = ctypes.string_at(pathname)
            observed["size"] = int(size.value)
            how = ctypes.cast(how_pointer, ctypes.POINTER(_OpenHow)).contents
            observed["flags"] = int(how.flags)
            observed["mode"] = int(how.mode)
            observed["resolve"] = int(how.resolve)
            return 42

        descriptor = _openat2_syscall(
            7, "nginx.conf", is_directory=False,
            syscall_fn=fake_syscall, machine="x86_64",
        )
        self.assertEqual(descriptor, 42)
        self.assertEqual(observed["number"], 437)
        self.assertEqual(observed["directory_fd"], 7)
        self.assertEqual(observed["pathname"], b"nginx.conf")
        self.assertEqual(observed["size"], ctypes.sizeof(_OpenHow))
        self.assertEqual(observed["mode"], 0)
        self.assertTrue(observed["flags"] & os.O_PATH)
        self.assertTrue(observed["flags"] & os.O_NOFOLLOW)
        self.assertTrue(observed["resolve"] & 0x08)  # RESOLVE_BENEATH
        self.assertTrue(observed["resolve"] & 0x04)  # RESOLVE_NO_SYMLINKS
        self.assertTrue(observed["resolve"] & 0x02)  # RESOLVE_NO_MAGICLINKS

    def test_unknown_syscall_abi_fails_closed(self):
        with self.assertRaises(ContainerPathTraversalError):
            _openat2_syscall(7, "nginx.conf", is_directory=False, machine="unknown-cpu")


if __name__ == "__main__":
    unittest.main()
