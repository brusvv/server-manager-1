#!/usr/bin/env python3
"""Mocked tests for the read-only Linux Docker Engine peer probe."""
from __future__ import annotations

import os
import socket
import stat
import struct
import unittest
from types import SimpleNamespace

import _loader  # noqa: F401
from nginx_host_evidence import EnginePeerIdentity
from nginx_linux_engine_peer import (
    ProcessSnapshot,
    _parse_proc_stat_start_time,
    _read_status_ids,
    probe_engine_peer,
    read_process_snapshot,
)

SOCKET_PATH = "/var/run/docker.sock"


class FakeSocket:
    def __init__(self, credentials):
        self.credentials = credentials
        self.connected_path = None
        self.closed = False
        self.timeout = None

    def settimeout(self, value):
        self.timeout = value

    def connect(self, path):
        self.connected_path = path

    def getsockopt(self, level, option, size):
        return self.credentials

    def close(self):
        self.closed = True


def _snapshot(pid=4321, uid=0, gid=0, executable="/usr/bin/dockerd",
              comm="dockerd", argv0="/usr/bin/dockerd", start=123456):
    return ProcessSnapshot(
        pid=pid, start_time_ticks=start, effective_uid=uid, effective_gid=gid,
        executable_path=executable, comm=comm, argv0=argv0,
        cgroup="0::/system.slice/docker.service",
    )


def _run(snapshot=None, *, credentials=None, snapshots=None, path_stat=None,
         collector_uid=0, socket_path=SOCKET_PATH):
    peer = snapshot or _snapshot()
    raw = credentials or struct.pack("3i", peer.pid, peer.effective_uid, peer.effective_gid)
    fake_socket = FakeSocket(raw)
    reads = iter(snapshots if snapshots is not None else (peer, peer))
    return probe_engine_peer(
        socket_path,
        socket_factory=lambda *_args: fake_socket,
        proc_reader=lambda _pid: next(reads),
        lstat_fn=lambda _path: path_stat or SimpleNamespace(
            st_mode=stat.S_IFSOCK | 0o660, st_uid=0, st_dev=8, st_ino=99
        ),
        collector_euid_fn=lambda: collector_uid,
        peercred_level=socket.SOL_SOCKET,
        peercred_option=1,
    ), fake_socket


class TestProcParsers(unittest.TestCase):
    def test_stat_parser_handles_spaces_and_parentheses_in_comm(self):
        # Tail fields start at field 3; field 22 is tail index 19.
        tail = "S " + " ".join(str(i) for i in range(1, 21))
        self.assertEqual(_parse_proc_stat_start_time(f"123 (daemon (worker)) {tail}"), 19)

    def test_stat_parser_rejects_missing_start_time(self):
        with self.assertRaises(ValueError):
            _parse_proc_stat_start_time("123 (dockerd) S 1 2")

    def test_status_parser_uses_effective_ids(self):
        content = "Name:\tdockerd\nUid:\t0\t0\t0\t0\nGid:\t0\t998\t998\t998\n"
        self.assertEqual(_read_status_ids(content), (0, 998))

    def test_status_parser_rejects_incomplete_ids(self):
        with self.assertRaises(ValueError):
            _read_status_ids("Uid:\t0\nGid:\t0\t0\t0\t0\n")


class TestEnginePeerProbe(unittest.TestCase):
    def test_accepts_direct_rootful_dockerd_peer(self):
        result, fake = _run()
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(result.peer_identity, EnginePeerIdentity(
            4321, 123456, 0, 0, "/usr/bin/dockerd"
        ))
        self.assertEqual(fake.connected_path, SOCKET_PATH)
        self.assertTrue(fake.closed)

    def test_rejects_non_root_collector(self):
        result, fake = _run(collector_uid=1000)
        self.assertFalse(result.valid)
        self.assertIn("collector must run with effective UID 0", result.diagnostics)
        self.assertIsNone(fake.connected_path)

    def test_rejects_non_socket_path(self):
        bad = SimpleNamespace(st_mode=stat.S_IFREG | 0o644, st_uid=0, st_dev=8, st_ino=99)
        result, _ = _run(path_stat=bad)
        self.assertFalse(result.valid)
        self.assertIn("configured Engine endpoint is not a Unix socket", result.diagnostics)

    def test_rejects_non_root_owned_socket(self):
        bad = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660, st_uid=1000, st_dev=8, st_ino=99)
        result, _ = _run(path_stat=bad)
        self.assertFalse(result.valid)
        self.assertIn("configured Engine socket must be owned by UID 0", result.diagnostics)

    def test_rejects_world_writable_socket(self):
        bad = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o666, st_uid=0, st_dev=8, st_ino=99)
        result, _ = _run(path_stat=bad)
        self.assertFalse(result.valid)
        self.assertIn("configured Engine socket must not be world-writable", result.diagnostics)

    def test_rejects_symlink_socket_path(self):
        bad = SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_uid=0, st_dev=8, st_ino=99)
        result, _ = _run(path_stat=bad)
        self.assertFalse(result.valid)
        self.assertIn("configured Engine endpoint is not a Unix socket", result.diagnostics)

    def test_rejects_proxy_process(self):
        result, _ = _run(_snapshot(executable="/usr/bin/socat", comm="socat",
                                  argv0="/usr/bin/socat"))
        self.assertFalse(result.valid)
        self.assertTrue(any("allowlist" in item for item in result.diagnostics))

    def test_rejects_unexpected_dockerd_path(self):
        result, _ = _run(_snapshot(executable="/opt/docker/dockerd"))
        self.assertFalse(result.valid)
        self.assertTrue(any("allowlist" in item for item in result.diagnostics))

    def test_rejects_process_name_spoofing(self):
        result, _ = _run(_snapshot(executable="/usr/bin/dockerd", comm="not-dockerd"))
        self.assertFalse(result.valid)
        self.assertTrue(any("comm" in item for item in result.diagnostics))

    def test_rejects_command_line_spoofing(self):
        result, _ = _run(_snapshot(executable="/usr/bin/dockerd", argv0="/tmp/other"))
        self.assertFalse(result.valid)
        self.assertTrue(any("argv[0]" in item for item in result.diagnostics))

    def test_rejects_peer_not_running_as_root(self):
        result, _ = _run(_snapshot(uid=1000, gid=1000))
        self.assertFalse(result.valid)
        self.assertTrue(any("rootful" in item for item in result.diagnostics))

    def test_rejects_peer_credential_mismatch(self):
        result, _ = _run(credentials=struct.pack("3i", 4321, 0, 0),
                         snapshots=(_snapshot(uid=0, gid=998), _snapshot(uid=0, gid=998)))
        self.assertFalse(result.valid)
        self.assertTrue(any("do not match SO_PEERCRED" in item for item in result.diagnostics))

    def test_rejects_pid_reuse_or_process_replacement(self):
        result, _ = _run(snapshots=(_snapshot(start=123), _snapshot(start=456)))
        self.assertFalse(result.valid)
        self.assertTrue(any("identity changed" in item for item in result.diagnostics))

    def test_rejects_socket_replacement_during_probe(self):
        before = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660, st_uid=0, st_dev=8, st_ino=99)
        after = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660, st_uid=0, st_dev=8, st_ino=100)
        reads = iter((before, after))
        result = probe_engine_peer(
            SOCKET_PATH,
            socket_factory=lambda *_args: FakeSocket(struct.pack("3i", 4321, 0, 0)),
            proc_reader=lambda _pid: _snapshot(),
            lstat_fn=lambda _path: next(reads),
            collector_euid_fn=lambda: 0,
            peercred_level=socket.SOL_SOCKET,
            peercred_option=1,
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("socket path changed" in item for item in result.diagnostics))

    def test_rejects_malformed_peer_credentials(self):
        result, _ = _run(credentials=b"bad")
        self.assertFalse(result.valid)
        self.assertTrue(any("invalid credential payload" in item for item in result.diagnostics))

    def test_rejects_invalid_socket_path(self):
        result, fake = _run(socket_path="/var/run/../docker.sock")
        self.assertFalse(result.valid)
        self.assertFalse(fake.closed)
        self.assertTrue(any("normalized absolute" in item for item in result.diagnostics))

    def test_rejects_procfs_unavailable(self):
        result, fake = _run(snapshots=())
        self.assertFalse(result.valid)
        self.assertTrue(fake.closed)


class TestReadProcessSnapshot(unittest.TestCase):
    def test_reads_procfs_identity_and_checks_start_time_twice(self):
        import tempfile

        with tempfile.TemporaryDirectory() as root:
            proc = os.path.join(root, "4321")
            os.mkdir(proc)
            os.mkdir(os.path.join(proc, "ns"))
            with open(os.path.join(proc, "ns", "pid"), "wb") as namespace_handle:
                namespace_handle.write(b"pid namespace")
            tail = "S " + " ".join(str(i) for i in range(1, 21))
            stat_text = f"4321 (dockerd) {tail}"
            for name, content in (
                ("stat", stat_text),
                ("status", "Uid:\t0\t0\t0\t0\nGid:\t0\t0\t0\t0\n"),
                ("comm", "dockerd\n"),
                ("cgroup", "0::/system.slice/docker.service\n"),
            ):
                with open(os.path.join(proc, name), "w", encoding="utf-8") as handle:
                    handle.write(content)
            with open(os.path.join(proc, "cmdline"), "wb") as handle:
                handle.write(b"/usr/bin/dockerd\0-H\0fd://\0")
            snapshot = read_process_snapshot(
                4321, proc_root=root,
                readlink=lambda _path: "/usr/bin/dockerd",
            )
            self.assertEqual(snapshot.pid, 4321)
            self.assertEqual(snapshot.start_time_ticks, 19)
            self.assertEqual(snapshot.argv0, "/usr/bin/dockerd")
            self.assertEqual(snapshot.effective_uid, 0)
            self.assertEqual(snapshot.pid_namespace_identity, (
                os.stat(os.path.join(proc, "ns", "pid")).st_dev,
                os.stat(os.path.join(proc, "ns", "pid")).st_ino,
            ))


if __name__ == "__main__":
    unittest.main()
