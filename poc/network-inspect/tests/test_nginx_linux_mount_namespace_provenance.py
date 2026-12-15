#!/usr/bin/env python3
"""Opt-in real-kernel test for fdinfo mnt_id provenance via /proc/<pid>/root.

Run only on a disposable rootful Linux host with CAP_SYS_ADMIN:
  NETWORK_INSPECT_RUN_MOUNT_NS_INTEGRATION=1 python -m unittest discover \
    -s poc/network-inspect/tests -p 'test_nginx_linux_mount_namespace_provenance.py' -v

The normal POC unit-test workflow skips this test. It is not a Docker test and
must not be treated as evidence for Docker Engine PID/namespace mapping.
"""
from __future__ import annotations

import ctypes
import errno
import os
import platform
import tempfile
import unittest

import _loader  # noqa: F401
from nginx_linux_process_root import ProcessRootError, open_process_root_handle
from nginx_linux_container_path import _openat2_syscall
from nginx_linux_mountinfo_collector import read_host_mountinfo


_RUN = os.environ.get("NETWORK_INSPECT_RUN_MOUNT_NS_INTEGRATION") == "1"
_LINUX = platform.system() == "Linux"
_SUPPORTED = (
    _LINUX
    and hasattr(os, "pidfd_open")
    and hasattr(os, "O_PATH")
    and hasattr(os, "O_NOFOLLOW")
    and hasattr(os, "fork")
)


def _mountinfo_entries(text: str):
    entries = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 10 or "-" not in fields:
            raise ValueError("malformed mountinfo line in integration snapshot")
        separator = fields.index("-")
        if separator < 6 or separator + 3 >= len(fields):
            raise ValueError("malformed mountinfo separator in integration snapshot")
        mount_id = int(fields[0])
        mountpoint = fields[4]
        for encoded, decoded in ((r"\040", " "), (r"\011", "\t"), (r"\012", "\n"), (r"\134", "\\")):
            mountpoint = mountpoint.replace(encoded, decoded)
        entries.append((mount_id, mountpoint, tuple(fields[6:separator])))
    return entries


def _read_pinned_mountinfo(proc_fd: int) -> str:
    descriptor = os.open(
        "mountinfo",
        os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW,
        dir_fd=proc_fd,
    )
    try:
        chunks = bytearray()
        while len(chunks) <= 256 * 1024:
            chunk = os.read(descriptor, min(8192, 256 * 1024 + 1 - len(chunks)))
            if not chunk:
                break
            chunks.extend(chunk)
        if len(chunks) > 256 * 1024:
            raise ValueError("target mountinfo snapshot exceeded size limit")
        return bytes(chunks).decode("utf-8")
    finally:
        os.close(descriptor)


def _fdinfo_mount_id(fd: int) -> int:
    descriptor = os.open(
        f"/proc/self/fdinfo/{fd}",
        os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW,
    )
    try:
        payload = os.read(descriptor, 8193)
    finally:
        os.close(descriptor)
    if len(payload) > 8192:
        raise ValueError("descriptor fdinfo record exceeded size limit")
    matches = [
        fields[1]
        for line in payload.decode("ascii").splitlines()
        if line.startswith("mnt_id:") and len(fields := line.split()) == 2
    ]
    if len(matches) != 1 or not matches[0].isdigit() or int(matches[0]) <= 0:
        raise ValueError("descriptor fdinfo has no unique positive mnt_id")
    return int(matches[0])


def _child_mount_namespace(
    source: str, target: str, nested_source: str, deep_source: str, new_root: str,
    ready_fd: int, release_fd: int
) -> None:
    """Fork child: create a private namespace with two nested bind-mount levels."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        unshare = libc.unshare
        unshare.argtypes = [ctypes.c_int]
        unshare.restype = ctypes.c_int
        mount = libc.mount
        mount.argtypes = [
            ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
            ctypes.c_ulong, ctypes.c_char_p,
        ]
        mount.restype = ctypes.c_int

        CLONE_NEWNS = 0x00020000
        MS_BIND = 4096
        MS_REC = 16384
        MS_PRIVATE = 1 << 18

        if unshare(CLONE_NEWNS) != 0:
            error = ctypes.get_errno()
            os.write(ready_fd, f"SKIP unshare: errno={error}\n".encode())
            os._exit(0)
        if mount(None, b"/", None, MS_REC | MS_PRIVATE, None) != 0:
            error = ctypes.get_errno()
            os.write(ready_fd, f"SKIP make-private: errno={error}\n".encode())
            os._exit(0)
        if mount(os.fsencode(source), os.fsencode(target), None, MS_BIND | MS_REC, None) != 0:
            error = ctypes.get_errno()
            os.write(ready_fd, f"SKIP outer bind-mount: errno={error}\n".encode())
            os._exit(0)
        nested_target = os.path.join(target, "nested")
        if mount(os.fsencode(nested_source), os.fsencode(nested_target), None, MS_BIND, None) != 0:
            error = ctypes.get_errno()
            os.write(ready_fd, f"SKIP nested bind-mount: errno={error}\n".encode())
            os._exit(0)
        deep_target = os.path.join(nested_target, "deeper")
        if mount(os.fsencode(deep_source), os.fsencode(deep_target), None, MS_BIND, None) != 0:
            error = ctypes.get_errno()
            os.write(ready_fd, f"SKIP deep bind-mount: errno={error}\n".encode())
            os._exit(0)

        os.write(ready_fd, b"READY\n")
        command = os.read(release_fd, 1)
        if command == b"r":
            try:
                os.chroot(new_root)
                os.chdir("/")
                os.write(ready_fd, b"ROOT_CHANGED\n")
            except OSError as exc:
                if exc.errno not in (errno.EPERM, errno.EACCES):
                    raise
                # CAP_SYS_CHROOT is independent from CAP_SYS_ADMIN. Keep the
                # namespace probe useful when chroot is unavailable.
                os.write(ready_fd, f"ROOT_CHROOT_UNAVAILABLE errno={exc.errno}\n".encode())
            command = os.read(release_fd, 1)
        if command == b"n":
            if unshare(CLONE_NEWNS) != 0:
                error = ctypes.get_errno()
                os.write(ready_fd, f"ERROR second unshare: errno={error}\n".encode())
                os._exit(2)
            os.write(ready_fd, b"NAMESPACE_CHANGED\n")
            os.read(release_fd, 1)
        os._exit(0)
    except BaseException as exc:
        try:
            os.write(ready_fd, f"ERROR {type(exc).__name__}: {exc}\n".encode())
        finally:
            os._exit(2)


@unittest.skipUnless(_SUPPORTED and _RUN, "opt-in rootful Linux mount-namespace integration test")
class TestMountNamespaceProvenance(unittest.TestCase):
    def test_host_opened_descriptors_resolve_in_target_process_mountinfo(self):
        with tempfile.TemporaryDirectory(prefix="network-inspect-mntns-") as temporary:
            source = os.path.join(temporary, "source")
            target = os.path.join(temporary, "target")
            nested_source = os.path.join(temporary, "nested-source")
            deep_source = os.path.join(temporary, "deep-source")
            new_root = os.path.join(temporary, "new-root")
            os.mkdir(source)
            os.mkdir(target)
            os.mkdir(nested_source)
            os.mkdir(deep_source)
            os.mkdir(os.path.join(nested_source, "deeper"))
            os.mkdir(new_root)
            os.mkdir(os.path.join(source, "nested"))
            with open(os.path.join(source, "probe.txt"), "wb") as stream:
                stream.write(b"outer mount namespace provenance probe\n")
            with open(os.path.join(nested_source, "nested-probe.txt"), "wb") as stream:
                stream.write(b"nested mount namespace provenance probe\n")
            with open(os.path.join(deep_source, "deep-probe.txt"), "wb") as stream:
                stream.write(b"deep nested mount namespace provenance probe\n")

            ready_read, ready_write = os.pipe()
            release_read, release_write = os.pipe()
            pid = os.fork()
            if pid == 0:
                os.close(ready_read)
                os.close(release_write)
                _child_mount_namespace(
                    source, target, nested_source, deep_source, new_root, ready_write, release_read
                )
                os._exit(2)

            os.close(ready_write)
            os.close(release_read)
            handle = None
            opened = []
            child_released = False
            release_write_open = True
            child_waited = False
            try:
                status = os.read(ready_read, 512).decode("utf-8", "replace").strip()
                if status.startswith("SKIP "):
                    self.skipTest(status)
                self.assertEqual(status, "READY", status)

                handle = open_process_root_handle(pid)
                collector_ns = os.stat("/proc/self/ns/mnt")
                self.assertNotEqual(
                    (collector_ns.st_dev, collector_ns.st_ino),
                    handle.mount_namespace_identity,
                    "test child did not enter a distinct mount namespace",
                )

                target_fd = _openat2_syscall(handle.root_fd, "target", is_directory=True)
                opened.append(target_fd)
                outer_probe_fd = _openat2_syscall(
                    target_fd, "probe.txt", is_directory=False
                )
                opened.append(outer_probe_fd)
                nested_fd = _openat2_syscall(
                    target_fd, "nested", is_directory=True
                )
                opened.append(nested_fd)
                nested_probe_fd = _openat2_syscall(
                    nested_fd, "nested-probe.txt", is_directory=False
                )
                opened.append(nested_probe_fd)
                deep_fd = _openat2_syscall(
                    nested_fd, "deeper", is_directory=True
                )
                opened.append(deep_fd)
                deep_probe_fd = _openat2_syscall(
                    deep_fd, "deep-probe.txt", is_directory=False
                )
                opened.append(deep_probe_fd)

                root_mount_id = _fdinfo_mount_id(handle.root_fd)
                outer_mount_id = _fdinfo_mount_id(outer_probe_fd)
                nested_mount_id = _fdinfo_mount_id(nested_probe_fd)
                deep_mount_id = _fdinfo_mount_id(deep_probe_fd)
                self.assertEqual(
                    len({root_mount_id, outer_mount_id, nested_mount_id, deep_mount_id}), 4,
                    "root and all three bind mounts must have distinct namespace-local IDs",
                )

                target_entries_before = _mountinfo_entries(
                    _read_pinned_mountinfo(handle.proc_fd)
                )
                collector_entries = _mountinfo_entries(read_host_mountinfo())
                target_entries_after = _mountinfo_entries(
                    _read_pinned_mountinfo(handle.proc_fd)
                )

                expected_mountpoints = {
                    root_mount_id: "/",
                    outer_mount_id: os.path.join(temporary, "target"),
                    nested_mount_id: os.path.join(temporary, "target", "nested"),
                    deep_mount_id: os.path.join(temporary, "target", "nested", "deeper"),
                }
                for mount_id, expected_mountpoint in expected_mountpoints.items():
                    matches = [entry for entry in target_entries_before if entry[0] == mount_id]
                    self.assertEqual(
                        len(matches), 1,
                        f"fdinfo mnt_id={mount_id} did not resolve exactly once in target mountinfo",
                    )
                    self.assertEqual(
                        matches[0][1], expected_mountpoint,
                        f"fdinfo mnt_id={mount_id} resolved to an unexpected mountpoint",
                    )

                stable_ids = set(expected_mountpoints)
                before_by_id = {
                    entry[0]: entry[1:] for entry in target_entries_before
                    if entry[0] in stable_ids
                }
                after_by_id = {
                    entry[0]: entry[1:] for entry in target_entries_after
                    if entry[0] in stable_ids
                }
                self.assertEqual(
                    before_by_id, after_by_id,
                    "target mountinfo changed during the descriptor probe",
                )
                collector_mountpoints = {entry[1] for entry in collector_entries}
                self.assertNotIn(
                    expected_mountpoints[outer_mount_id], collector_mountpoints,
                    "collector namespace unexpectedly contains the child-only outer bind mount",
                )
                self.assertNotIn(
                    expected_mountpoints[nested_mount_id], collector_mountpoints,
                    "collector namespace unexpectedly contains the child-only nested bind mount",
                )
                self.assertNotIn(
                    expected_mountpoints[deep_mount_id], collector_mountpoints,
                    "collector namespace unexpectedly contains the child-only deep bind mount",
                )
                self.assertTrue(handle.revalidate())
                root_entry = next(
                    entry for entry in target_entries_before if entry[0] == root_mount_id
                )
                print(
                    "MOUNT_NS_PROVENANCE "
                    f"kernel={platform.release()} arch={platform.machine()} "
                    f"collector_ns={(collector_ns.st_dev, collector_ns.st_ino)} "
                    f"target_ns={handle.mount_namespace_identity} "
                    f"root_mnt_id={root_mount_id} outer_bind_mnt_id={outer_mount_id} "
                    f"nested_bind_mnt_id={nested_mount_id} deep_bind_mnt_id={deep_mount_id} "
                    f"root_optional_fields={root_entry[2]}"
                )

                os.write(release_write, b"r")
                root_status = os.read(ready_read, 512).decode("utf-8", "replace").strip()
                if root_status == "ROOT_CHANGED":
                    with self.assertRaisesRegex(ProcessRootError, "root directory changed"):
                        handle.revalidate()
                    print("MOUNT_NS_PROVENANCE process_root_drift=detected")
                else:
                    self.assertTrue(
                        root_status.startswith("ROOT_CHROOT_UNAVAILABLE "),
                        f"unexpected process-root probe response: {root_status}",
                    )
                    print(f"MOUNT_NS_PROVENANCE process_root_drift=not_tested ({root_status})")

                os.write(release_write, b"n")
                namespace_status = os.read(ready_read, 512).decode("utf-8", "replace").strip()
                self.assertEqual(namespace_status, "NAMESPACE_CHANGED", namespace_status)
                with self.assertRaisesRegex(ProcessRootError, "mount namespace changed"):
                    handle.revalidate()

                os.write(release_write, b"x")
                os.close(release_write)
                release_write_open = False
                child_released = True
                _pid, wait_status = os.waitpid(pid, 0)
                child_waited = True
                self.assertEqual(os.waitstatus_to_exitcode(wait_status), 0)
                with self.assertRaisesRegex(ProcessRootError, "target process exited"):
                    handle.revalidate()
            finally:
                for descriptor in reversed(opened):
                    try:
                        os.close(descriptor)
                    except OSError:
                        pass
                if handle is not None:
                    handle.close()
                if not child_released:
                    try:
                        os.write(release_write, b"x")
                    except OSError:
                        pass
                if release_write_open:
                    os.close(release_write)
                os.close(ready_read)
                if not child_waited:
                    try:
                        _pid, wait_status = os.waitpid(pid, 0)
                        if os.waitstatus_to_exitcode(wait_status) not in (0,):
                            self.fail("mount-namespace child exited abnormally")
                    except ChildProcessError:
                        pass


if __name__ == "__main__":
    unittest.main()
