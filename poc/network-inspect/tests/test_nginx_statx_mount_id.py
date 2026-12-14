#!/usr/bin/env python3
"""Tests for direct STATX_MNT_ID_UNIQUE extraction and fail-closed behavior."""
from __future__ import annotations

import ctypes
import errno
import struct
import unittest

import _loader  # noqa: F401
from nginx_statx_mount_id import (
    AT_EMPTY_PATH,
    STATX_MNT_ID_UNIQUE,
    StatxMountIdError,
    get_unique_mount_id,
    parse_statx_unique_mount_id,
)


def _buffer(*, mask=STATX_MNT_ID_UNIQUE, mount_id=987654321):
    payload = bytearray(256)
    struct.pack_into("=I", payload, 0, mask)
    struct.pack_into("=Q", payload, 144, mount_id)
    return bytes(payload)


class TestStatxUniqueMountId(unittest.TestCase):
    def test_parses_unique_mount_id(self):
        self.assertEqual(parse_statx_unique_mount_id(_buffer()), 987654321)

    def test_rejects_missing_stx_mask_bit(self):
        with self.assertRaisesRegex(StatxMountIdError, "did not provide"):
            parse_statx_unique_mount_id(_buffer(mask=0x1000))

    def test_rejects_zero_mount_id(self):
        with self.assertRaisesRegex(StatxMountIdError, "invalid unique"):
            parse_statx_unique_mount_id(_buffer(mount_id=0))

    def test_rejects_wrong_buffer_size(self):
        with self.assertRaises(StatxMountIdError):
            parse_statx_unique_mount_id(b"short")

    def test_rejects_unknown_architecture(self):
        with self.assertRaisesRegex(StatxMountIdError, "not allowlisted"):
            get_unique_mount_id(3, syscall_fn=lambda *_args: 0, machine="unknown-cpu")

    def test_rejects_invalid_descriptor(self):
        with self.assertRaises(StatxMountIdError):
            get_unique_mount_id(-1, syscall_fn=lambda *_args: 0, machine="x86_64")

    def test_calls_statx_on_same_fd_with_empty_path_and_requested_mask(self):
        calls = []
        def fake_syscall(number, fd, path, flags, mask, output):
            calls.append((number.value, fd.value, path.value, flags.value, mask.value))
            ctypes.memmove(output, _buffer(), 256)
            return 0
        result = get_unique_mount_id(17, syscall_fn=fake_syscall, machine="x86_64")
        self.assertEqual(result, 987654321)
        self.assertEqual(calls, [(332, 17, b"", AT_EMPTY_PATH, STATX_MNT_ID_UNIQUE)])

    def test_syscall_enosys_fails_closed(self):
        def fake_syscall(*_args):
            ctypes.set_errno(errno.ENOSYS)
            return -1
        with self.assertRaises(StatxMountIdError):
            get_unique_mount_id(4, syscall_fn=fake_syscall, machine="x86_64")


if __name__ == "__main__":
    unittest.main()
