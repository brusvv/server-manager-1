#!/usr/bin/env python3
"""Bounded read-only acquisition of the current Linux host mountinfo snapshot."""
from __future__ import annotations

import os
import stat
from typing import Any

HOST_MOUNTINFO_PATH = "/proc/self/mountinfo"
MAX_MOUNTINFO_BYTES = 256 * 1024
_READ_CHUNK_BYTES = 8192


def read_host_mountinfo(*, os_api: Any = os) -> str:
    """Read the fixed proc mountinfo file without following its final component.

    This is a bounded snapshot read only. It does not pin the mount namespace
    or prove that mount topology remained unchanged after the read.
    """
    required = ("O_RDONLY", "O_CLOEXEC", "O_NOFOLLOW")
    if any(not hasattr(os_api, name) for name in required):
        raise OSError("platform lacks required no-follow read flags")
    flags = os_api.O_RDONLY | os_api.O_CLOEXEC | os_api.O_NOFOLLOW
    descriptor = os_api.open(HOST_MOUNTINFO_PATH, flags)
    try:
        metadata = os_api.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise OSError("/proc/self/mountinfo did not open as a regular proc file")
        payload = bytearray()
        while len(payload) <= MAX_MOUNTINFO_BYTES:
            remaining = MAX_MOUNTINFO_BYTES + 1 - len(payload)
            chunk = os_api.read(descriptor, min(_READ_CHUNK_BYTES, remaining))
            if not isinstance(chunk, bytes):
                raise OSError("mountinfo reader returned non-byte data")
            if not chunk:
                break
            payload.extend(chunk)
        if len(payload) > MAX_MOUNTINFO_BYTES:
            raise OSError("host mountinfo exceeds the configured size limit")
        try:
            text = bytes(payload).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise OSError("host mountinfo is not valid UTF-8") from exc
        if not text.strip() or "\x00" in text:
            raise OSError("host mountinfo is empty or contains NUL")
        return text
    finally:
        os_api.close(descriptor)
