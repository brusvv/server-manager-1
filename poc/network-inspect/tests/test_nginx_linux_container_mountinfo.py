#!/usr/bin/env python3
"""Tests for binding descriptor mount IDs to same-namespace Engine mountinfo."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

import _loader  # noqa: F401
from nginx_linux_engine_session import EngineExecResult
from nginx_linux_container_mountinfo import (
    ContainerMountInfoError,
    bind_container_mountinfo,
    parse_engine_mountinfo_snapshot,
    parse_mountinfo_text,
)


SAMPLE = (
    "1 1 0:1 / / rw - rootfs rootfs rw\n"
    "42 1 8:1 / /etc/nginx rw shared:7 - ext4 /dev/vda1 rw,relatime\n"
)


class FakeSession:
    def __init__(self, stdout: bytes, *, valid=True, exit_code=0, stderr=b""):
        self.container_id = "a" * 64
        self.proc_root = "/proc"
        self.closed = False
        self.stdout = stdout
        self.valid = valid
        self.exit_code = exit_code
        self.stderr = stderr
        self.calls = 0

    def run_mountinfo_snapshot(self):
        self.calls += 1
        return EngineExecResult(
            self.valid, self.exit_code, self.stdout, self.stderr, ()
        )


class FakeRoot:
    def __init__(self, stdout: bytes, *, namespace=(8, 55)):
        self.session = FakeSession(stdout)
        self.process_root = SimpleNamespace(mount_namespace_identity=namespace)
        self.closed = False
        self.revalidations = 0

    def revalidate(self):
        self.revalidations += 1
        return SimpleNamespace(valid=True, diagnostics=())


class FakeOS:
    def __init__(self, namespace=(8, 55)):
        self.namespace = namespace

    def stat(self, path):
        if path != "/proc/self/ns/mnt":
            raise AssertionError(path)
        return SimpleNamespace(st_dev=self.namespace[0], st_ino=self.namespace[1])


class TestMountInfoParser(unittest.TestCase):
    def test_parses_mount_records_and_optional_fields(self):
        entries = parse_mountinfo_text(SAMPLE)
        self.assertEqual([entry.mount_id for entry in entries], [1, 42])
        self.assertEqual(entries[1].parent_id, 1)
        self.assertEqual(entries[1].mount_point, "/etc/nginx")
        self.assertEqual(entries[1].optional_fields, ("shared:7",))
        self.assertEqual(entries[1].filesystem_type, "ext4")

    def test_decodes_kernel_path_escapes(self):
        text = "7 1 8:1 / /srv/nginx\\040conf rw - ext4 /dev/vda1 rw\n"
        entries = parse_mountinfo_text(text)
        self.assertEqual(entries[0].mount_point, "/srv/nginx conf")

    def test_rejects_duplicate_mount_ids(self):
        duplicate = SAMPLE + "42 1 8:1 / /duplicate rw - ext4 /dev/vda1 rw\n"
        with self.assertRaises(ContainerMountInfoError):
            parse_mountinfo_text(duplicate)

    def test_rejects_malformed_separator_and_field_count(self):
        for text in ("1 1 0:1 / / rw rootfs rootfs rw\n",
                     "1 1 0:1 / / rw - ext4\n"):
            with self.subTest(text=text):
                with self.assertRaises(ContainerMountInfoError):
                    parse_mountinfo_text(text)

    def test_rejects_unknown_octal_escape(self):
        with self.assertRaises(ContainerMountInfoError):
            parse_mountinfo_text("7 1 8:1 / /bad\\777path rw - ext4 /dev/vda1 rw\n")

    def test_engine_snapshot_requires_stable_namespace_framing(self):
        payload = (
            "SMNS1 8 55\n" + SAMPLE + "\nSMNS1-END 8 55\n"
        ).encode()
        parsed = parse_engine_mountinfo_snapshot(payload)
        self.assertEqual(parsed.namespace_identity, (8, 55))
        self.assertEqual(len(parsed.entries), 2)

    def test_engine_snapshot_rejects_namespace_drift(self):
        payload = (
            "SMNS1 8 55\n" + SAMPLE + "\nSMNS1-END 8 56\n"
        ).encode()
        with self.assertRaises(ContainerMountInfoError):
            parse_engine_mountinfo_snapshot(payload)

    def test_engine_snapshot_rejects_incomplete_framing(self):
        with self.assertRaises(ContainerMountInfoError):
            parse_engine_mountinfo_snapshot(b"SMNS1 8 55\n" + SAMPLE.encode())


class TestContainerMountInfoBinding(unittest.TestCase):
    def setUp(self):
        payload = ("SMNS1 8 55\n" + SAMPLE + "\nSMNS1-END 8 55\n").encode()
        self.root = FakeRoot(payload)
        self.collection = SimpleNamespace(
            valid=True,
            container_id="a" * 64,
            path="/etc/nginx",
            inspection=SimpleNamespace(
                valid=True,
                path="/etc/nginx",
                components=(
                    SimpleNamespace(path="/"),
                    SimpleNamespace(path="/etc/nginx"),
                ),
            ),
            mount_ids=(1, 42),
            unique_mount_ids=(1001, 1042),
            mount_boundaries=(
                SimpleNamespace(
                    parent_path="/",
                    component_path="/etc/nginx",
                    parent_mount_id=1,
                    component_mount_id=42,
                ),
            ),
        )

    def test_binds_all_descriptor_mount_ids_to_same_namespace_snapshot(self):
        result = bind_container_mountinfo(
            container_root=self.root,
            collection=self.collection,
            os_api=FakeOS(),
        )
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(result.binding.namespace_identity, (8, 55))
        self.assertEqual([item.mountinfo.mount_point for item in result.binding.observations],
                         ["/", "/etc/nginx"])
        self.assertEqual(self.root.session.calls, 1)
        self.assertEqual(self.root.revalidations, 1)

    def test_rejects_collector_namespace_mismatch_before_engine_snapshot(self):
        result = bind_container_mountinfo(
            container_root=self.root,
            collection=self.collection,
            os_api=FakeOS(namespace=(8, 99)),
        )
        self.assertFalse(result.valid)
        self.assertIsNone(result.binding)
        self.assertIn("different mount namespace", result.diagnostics[0])
        self.assertEqual(self.root.session.calls, 0)

    def test_rejects_engine_namespace_mismatch(self):
        payload = ("SMNS1 8 56\n" + SAMPLE + "\nSMNS1-END 8 56\n").encode()
        self.root.session.stdout = payload
        result = bind_container_mountinfo(
            container_root=self.root,
            collection=self.collection,
            os_api=FakeOS(),
        )
        self.assertFalse(result.valid)
        self.assertIn("differs from the pinned", result.diagnostics[0])

    def test_rejects_mount_id_missing_from_engine_mountinfo(self):
        self.collection.mount_ids = (1, 999)
        result = bind_container_mountinfo(
            container_root=self.root,
            collection=self.collection,
            os_api=FakeOS(),
        )
        self.assertFalse(result.valid)
        self.assertIn("absent from", result.diagnostics[0])

    def test_rejects_failed_engine_snapshot(self):
        self.root.session.valid = False
        result = bind_container_mountinfo(
            container_root=self.root,
            collection=self.collection,
            os_api=FakeOS(),
        )
        self.assertFalse(result.valid)
        self.assertIn("did not complete cleanly", result.diagnostics[0])

    def test_rejects_collection_for_another_container(self):
        self.collection.container_id = "b" * 64
        result = bind_container_mountinfo(
            container_root=self.root,
            collection=self.collection,
            os_api=FakeOS(),
        )
        self.assertFalse(result.valid)
        self.assertIn("collection or its same-session Engine root is invalid", result.diagnostics[0])

    def test_preserves_boundary_when_only_unique_mount_id_changes(self):
        self.collection.mount_ids = (1, 1)
        self.collection.unique_mount_ids = (1001, 1042)
        self.collection.mount_boundaries = (
            SimpleNamespace(
                parent_path="/",
                component_path="/etc/nginx",
                parent_mount_id=1,
                component_mount_id=1,
            ),
        )
        result = bind_container_mountinfo(
            container_root=self.root,
            collection=self.collection,
            os_api=FakeOS(),
        )
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(
            result.binding.mount_boundaries,
            (("/", "/etc/nginx", 1, 1),),
        )

    def test_rejects_boundary_not_supported_by_adjacent_observations(self):
        self.collection.mount_boundaries = (
            SimpleNamespace(
                parent_path="/wrong-parent",
                component_path="/etc/nginx",
                parent_mount_id=1,
                component_mount_id=42,
            ),
        )
        result = bind_container_mountinfo(
            container_root=self.root,
            collection=self.collection,
            os_api=FakeOS(),
        )
        self.assertFalse(result.valid)
        self.assertIn("boundary records do not match", result.diagnostics[0])

    def test_rejects_unaligned_mount_id_arrays(self):
        self.collection.unique_mount_ids = (1001,)
        result = bind_container_mountinfo(
            container_root=self.root,
            collection=self.collection,
            os_api=FakeOS(),
        )
        self.assertFalse(result.valid)
        self.assertIn("not aligned", result.diagnostics[0])


if __name__ == "__main__":
    unittest.main()
