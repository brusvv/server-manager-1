#!/usr/bin/env python3
"""Tests for explicit host/runtime Docker bind mount mapping."""

from __future__ import annotations

import unittest

import _loader  # noqa: F401
from nginx_mount_mapping import resolve_bind_mount_mapping


HOST = "/srv/server-manager/stream.conf"
RUNTIME = "/etc/nginx/server-manager/stream.conf"


def _bind(source="/srv/server-manager", destination="/etc/nginx/server-manager", rw=True):
    return {"Type": "bind", "Source": source, "Destination": destination, "RW": rw}


class TestResolveBindMountMapping(unittest.TestCase):
    def test_directory_mount_maps_matching_relative_suffix(self):
        result = resolve_bind_mount_mapping(HOST, RUNTIME, [_bind()])
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(result.mapping.relative_path, "stream.conf")
        self.assertEqual(result.mapping.mount_source, "/srv/server-manager")
        self.assertEqual(result.mapping.mount_destination, "/etc/nginx/server-manager")
        self.assertTrue(result.mapping.read_write)

    def test_exact_file_bind_mount_maps_to_destination(self):
        result = resolve_bind_mount_mapping(
            HOST, RUNTIME, [_bind(HOST, RUNTIME, rw=False)]
        )
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(result.mapping.relative_path, ".")
        self.assertFalse(result.mapping.read_write)

    def test_non_bind_mount_is_not_accepted_as_host_mapping(self):
        mount = {"Type": "volume", "Name": "nginx-config", "Destination": "/etc/nginx", "RW": True}
        result = resolve_bind_mount_mapping(HOST, RUNTIME, [mount])
        self.assertFalse(result.valid)
        self.assertIsNone(result.mapping)

    def test_missing_mapping_fails_closed(self):
        result = resolve_bind_mount_mapping(HOST, RUNTIME, [_bind("/srv/other", "/etc/other")])
        self.assertFalse(result.valid)
        self.assertTrue(any("no Docker bind mount" in x for x in result.diagnostics))

    def test_ambiguous_overlapping_bind_mappings_are_rejected(self):
        mounts = [
            _bind("/srv", "/etc/nginx"),
            _bind("/srv/server-manager", "/etc/nginx/server-manager"),
        ]
        result = resolve_bind_mount_mapping(HOST, RUNTIME, mounts)
        self.assertFalse(result.valid)
        self.assertTrue(any("ambiguous" in x for x in result.diagnostics))

    def test_nested_volume_mount_shadowing_include_path_is_rejected(self):
        mounts = [
            _bind("/srv", "/etc/nginx"),
            {"Type": "volume", "Name": "override", "Destination": "/etc/nginx/server-manager", "RW": True},
        ]
        result = resolve_bind_mount_mapping(HOST, RUNTIME, mounts)
        self.assertFalse(result.valid)
        self.assertIsNone(result.mapping)
        self.assertTrue(any("overlays" in item for item in result.diagnostics))

    def test_mount_at_exact_include_path_is_rejected(self):
        mounts = [
            _bind(),
            {"Type": "volume", "Name": "override", "Destination": RUNTIME, "RW": True},
        ]
        result = resolve_bind_mount_mapping(HOST, RUNTIME, mounts)
        self.assertFalse(result.valid)
        self.assertTrue(any("shares selected mount destination" in item for item in result.diagnostics))

    def test_ancestor_mount_above_selected_mount_does_not_shadow_target(self):
        mounts = [
            _bind(),
            {"Type": "volume", "Name": "parent", "Destination": "/etc/nginx", "RW": True},
        ]
        result = resolve_bind_mount_mapping(HOST, RUNTIME, mounts)
        self.assertTrue(result.valid, result.diagnostics)

    def test_relative_paths_are_rejected(self):
        result = resolve_bind_mount_mapping("srv/stream.conf", RUNTIME, [_bind()])
        self.assertFalse(result.valid)

    def test_dot_segments_are_rejected(self):
        result = resolve_bind_mount_mapping("/srv/../stream.conf", RUNTIME, [_bind()])
        self.assertFalse(result.valid)

    def test_root_mount_paths_are_rejected(self):
        result = resolve_bind_mount_mapping(HOST, RUNTIME, [_bind("/", "/")])
        self.assertFalse(result.valid)

    def test_non_boolean_rw_is_rejected(self):
        result = resolve_bind_mount_mapping(HOST, RUNTIME, [_bind(rw="true")])
        self.assertFalse(result.valid)
        self.assertTrue(any(".RW must be a boolean" in x for x in result.diagnostics))

    def test_malformed_mount_entry_is_rejected(self):
        result = resolve_bind_mount_mapping(HOST, RUNTIME, [_bind(), "not-a-mount"])
        self.assertFalse(result.valid)
        self.assertTrue(any("not an object" in x for x in result.diagnostics))

    def test_missing_mount_list_is_rejected(self):
        result = resolve_bind_mount_mapping(HOST, RUNTIME, None)
        self.assertFalse(result.valid)


if __name__ == "__main__":
    unittest.main()
