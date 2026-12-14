#!/usr/bin/env python3
"""Tests for pure host/container bind-mount device+inode comparison."""
from __future__ import annotations

import unittest

import _loader  # noqa: F401
from nginx_filesystem_inspector import inspect_path_evidence
from nginx_linux_engine_api import EnginePeerIdentity
from nginx_linux_engine_mount_binding import (
    EngineMountBinding, EngineMountBindingResult,
)
from nginx_mount_mapping import BindMountMapping, MountMappingResult
from nginx_host_container_identity import (
    INDETERMINATE, MATCHED, MISMATCHED,
    compare_host_container_bind_mount_identity,
)

HOST = "/opt/nginx/stream.d/managed.conf"
RUNTIME = "/etc/nginx/stream.d/managed.conf"
SOURCE = "/opt/nginx"
DESTINATION = "/etc/nginx"


def _inspection(path, *, inode_delta=0, device=8, invalid=False):
    parts = path.strip("/").split("/")
    chain = ("/",) + tuple("/" + "/".join(parts[:i]) for i in range(1, len(parts) + 1))
    observations = []
    for i, component in enumerate(chain):
        directory = i < len(chain) - 1
        # The mount roots and relative descendants are deliberately assigned
        # equal identity pairs; ancestors above each bind root are unrelated.
        if component in (SOURCE, DESTINATION):
            inode = 20
        elif component.endswith("/stream.d"):
            inode = 21
        elif component == path:
            inode = 22 + inode_delta
        else:
            inode = 100 + i + (0 if path == HOST else 1000)
        observations.append({
            "path": component,
            "kind": "directory" if directory else "regular",
            "mode": 0o755 if directory else 0o644,
            "uid": 0, "gid": 0, "device": device, "inode": inode,
            "is_symlink": False,
        })
    result = inspect_path_evidence(path, observations)
    if invalid:
        from dataclasses import replace
        return replace(result, valid=False)
    return result


def _binding(*, valid=True, host_path=HOST, runtime_path=RUNTIME,
             source=SOURCE, destination=DESTINATION, relative="stream.d/managed.conf"):
    mapping = BindMountMapping(
        host_path=host_path, runtime_path=runtime_path,
        mount_source=source, mount_destination=destination,
        relative_path=relative, read_write=False,
    )
    binding = EngineMountBinding(
        engine_id="engine-123", container_id="a" * 64,
        engine_peer=EnginePeerIdentity(4321, 123456, 0, 0, "/usr/bin/dockerd"),
        mapping=mapping,
    )
    return EngineMountBindingResult(valid, binding if valid else None, ())


class TestHostContainerIdentityComparison(unittest.TestCase):
    def test_matches_only_aligned_components_beneath_mount_roots(self):
        result = compare_host_container_bind_mount_identity(
            binding_result=_binding(),
            host_inspection=_inspection(HOST),
            container_inspection=_inspection(RUNTIME),
        )
        self.assertEqual(result.status, MATCHED)
        self.assertEqual([item.relative_path for item in result.compared_components],
                         [".", "stream.d", "stream.d/managed.conf"])
        self.assertTrue(all(item.matched for item in result.compared_components))
        self.assertEqual(result.engine_id, "engine-123")

    def test_rejects_inode_mismatch(self):
        result = compare_host_container_bind_mount_identity(
            binding_result=_binding(),
            host_inspection=_inspection(HOST),
            container_inspection=_inspection(RUNTIME, inode_delta=1),
        )
        self.assertEqual(result.status, MISMATCHED)
        self.assertTrue(any("st_dev, st_ino" in item for item in result.diagnostics))

    def test_rejects_device_mismatch(self):
        result = compare_host_container_bind_mount_identity(
            binding_result=_binding(),
            host_inspection=_inspection(HOST, device=8),
            container_inspection=_inspection(RUNTIME, device=9),
        )
        self.assertEqual(result.status, MISMATCHED)

    def test_ignores_different_absolute_ancestors_above_mount_roots(self):
        result = compare_host_container_bind_mount_identity(
            binding_result=_binding(),
            host_inspection=_inspection(HOST),
            container_inspection=_inspection(RUNTIME),
        )
        self.assertEqual(result.status, MATCHED)
        self.assertNotIn("/", [item.relative_path for item in result.compared_components])
        self.assertNotIn("opt", [item.relative_path for item in result.compared_components])
        self.assertNotIn("etc", [item.relative_path for item in result.compared_components])

    def test_rejects_invalid_binding_as_indeterminate(self):
        result = compare_host_container_bind_mount_identity(
            binding_result=_binding(valid=False),
            host_inspection=_inspection(HOST),
            container_inspection=_inspection(RUNTIME),
        )
        self.assertEqual(result.status, INDETERMINATE)

    def test_rejects_invalid_filesystem_inspection(self):
        result = compare_host_container_bind_mount_identity(
            binding_result=_binding(),
            host_inspection=_inspection(HOST, invalid=True),
            container_inspection=_inspection(RUNTIME),
        )
        self.assertEqual(result.status, INDETERMINATE)

    def test_rejects_inspection_path_mismatch(self):
        result = compare_host_container_bind_mount_identity(
            binding_result=_binding(),
            host_inspection=_inspection("/opt/nginx/other.conf"),
            container_inspection=_inspection(RUNTIME),
        )
        self.assertEqual(result.status, INDETERMINATE)

    def test_rejects_missing_mount_root_component(self):
        result = compare_host_container_bind_mount_identity(
            binding_result=_binding(source="/opt/missing"),
            host_inspection=_inspection(HOST),
            container_inspection=_inspection(RUNTIME),
        )
        self.assertEqual(result.status, INDETERMINATE)

    def test_rejects_relative_suffix_mismatch(self):
        result = compare_host_container_bind_mount_identity(
            binding_result=_binding(relative="different/file"),
            host_inspection=_inspection(HOST),
            container_inspection=_inspection(RUNTIME),
        )
        self.assertEqual(result.status, INDETERMINATE)

    def test_rejects_different_component_kinds(self):
        host = _inspection(HOST)
        container = _inspection(RUNTIME)
        from dataclasses import replace
        changed = list(container.components)
        changed[-1] = replace(changed[-1], kind="other")
        container = replace(container, components=tuple(changed))
        result = compare_host_container_bind_mount_identity(
            binding_result=_binding(),
            host_inspection=host,
            container_inspection=container,
        )
        self.assertEqual(result.status, INDETERMINATE)

    def test_does_not_use_uid_or_gid_as_identity(self):
        host = _inspection(HOST)
        container = _inspection(RUNTIME)
        from dataclasses import replace
        changed = list(container.components)
        changed[-1] = replace(changed[-1], uid=100000, gid=100000)
        container = replace(container, components=tuple(changed))
        result = compare_host_container_bind_mount_identity(
            binding_result=_binding(),
            host_inspection=host,
            container_inspection=container,
        )
        self.assertEqual(result.status, MATCHED)


if __name__ == "__main__":
    unittest.main()
