#!/usr/bin/env python3
"""Direct Linux statx(2) probe for STATX_MNT_ID_UNIQUE on an open descriptor.

The syscall is invoked through libc.syscall so no libc statx wrapper or
development headers are required. Unsupported architectures and kernels fail
closed. The caller must keep the descriptor open for the duration of the call.
"""
from __future__ import annotations

import ctypes
import os
import platform
import struct

AT_EMPTY_PATH = 0x1000
STATX_MNT_ID_UNIQUE = 0x4000
_STATX_BUFFER_SIZE = 256
_STX_MASK_OFFSET = 0
_STX_MNT_ID_OFFSET = 144

# Linux syscall numbers. Deliberately whitelist architectures whose ABI is
# explicitly known; do not guess a syscall number on an unknown architecture.
_SYSCALL_NUMBERS = {
    "x86_64": 332,
    "amd64": 332,
    "aarch64": 291,
    "arm64": 291,
    "armv7l": 397,
    "i386": 383,
    "i686": 383,
    "riscv64": 291,
}


class StatxMountIdError(OSError):
    """The kernel could not provide a trustworthy unique mount ID."""


def parse_statx_unique_mount_id(payload: bytes) -> int:
    if not isinstance(payload, bytes) or len(payload) != _STATX_BUFFER_SIZE:
        raise StatxMountIdError("statx returned an invalid structure size")
    mask = struct.unpack_from("=I", payload, _STX_MASK_OFFSET)[0]
    if not mask & STATX_MNT_ID_UNIQUE:
        raise StatxMountIdError("kernel did not provide STATX_MNT_ID_UNIQUE")
    mount_id = struct.unpack_from("=Q", payload, _STX_MNT_ID_OFFSET)[0]
    if mount_id <= 0:
        raise StatxMountIdError("kernel returned an invalid unique mount ID")
    return mount_id


def get_unique_mount_id(
    descriptor: int,
    *,
    syscall_fn=None,
    machine: str | None = None,
) -> int:
    """Return STATX_MNT_ID_UNIQUE for descriptor, or fail closed."""
    if isinstance(descriptor, bool) or not isinstance(descriptor, int) or descriptor < 0:
        raise StatxMountIdError("file descriptor must be a non-negative integer")
    architecture = (machine or platform.machine()).lower()
    syscall_number = _SYSCALL_NUMBERS.get(architecture)
    if syscall_number is None:
        raise StatxMountIdError(f"statx syscall ABI is not allowlisted for {architecture!r}")

    if syscall_fn is None:
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            syscall_fn = libc.syscall
            syscall_fn.restype = ctypes.c_long
        except (OSError, AttributeError) as exc:
            raise StatxMountIdError("libc syscall interface is unavailable") from exc

    buffer = ctypes.create_string_buffer(_STATX_BUFFER_SIZE)
    ctypes.set_errno(0)
    result = syscall_fn(
        ctypes.c_long(syscall_number),
        ctypes.c_int(descriptor),
        ctypes.c_char_p(b""),
        ctypes.c_int(AT_EMPTY_PATH),
        ctypes.c_uint(STATX_MNT_ID_UNIQUE),
        ctypes.byref(buffer),
    )
    if result != 0:
        error_number = ctypes.get_errno()
        if error_number:
            raise StatxMountIdError(error_number, os.strerror(error_number))
        raise StatxMountIdError("statx syscall failed without errno")
    return parse_statx_unique_mount_id(buffer.raw)
