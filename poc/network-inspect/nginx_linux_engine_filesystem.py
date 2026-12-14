#!/usr/bin/env python3
"""Collect a complete container path chain through a verified Engine session.

No Docker CLI is used. Every GNU-stat probe is executed through the same
peer-verified Unix socket session, and two full metadata walks must match.
"""
from __future__ import annotations

import posixpath
import re
import stat
from dataclasses import dataclass
from typing import Any, Callable

from nginx_filesystem_inspector import FilesystemInspection, inspect_path_evidence
from nginx_linux_engine_api import EngineAPIResult
from nginx_linux_engine_session import (
    EngineExecResult,
    EngineSessionOpenResult,
    VerifiedEngineSession,
    open_verified_engine_session,
)

_STAT_VERSION_PREFIX = "stat (GNU coreutils)"


@dataclass(frozen=True)
class EngineFilesystemCollectionResult:
    valid: bool
    engine_result: EngineAPIResult | None
    container_id: str | None
    inspection: FilesystemInspection | None
    diagnostics: tuple[str, ...]
    mount_namespace_samples: tuple[tuple[int, int], ...] = ()
    mount_id_samples: tuple[tuple[int, ...], ...] = ()


def _path_chain(path: str) -> tuple[str, ...]:
    parts = path.strip("/").split("/")
    return ("/",) + tuple(
        "/" + "/".join(parts[:index]) for index in range(1, len(parts) + 1)
    )


def _parse_stat_output(stdout: object, path: str) -> tuple[dict[str, Any] | None, tuple[int, int] | None, int | None, str | None]:
    if not isinstance(stdout, bytes):
        return None, None, None, f"GNU stat returned non-byte output for {path!r}"
    try:
        text = stdout.decode("ascii")
    except UnicodeDecodeError:
        return None, None, None, f"GNU stat returned non-ASCII metadata for {path!r}"
    match = re.fullmatch(r"SMST2 ([0-9]+) ([0-9]+) ([0-9]+)\n([^\n]+)\nSMST2-END ([0-9]+) ([0-9]+)\n?", text)
    if match is None:
        return None, None, None, f"GNU stat namespace framing is malformed for {path!r}"
    namespace_before = (int(match.group(1)), int(match.group(2)))
    mount_id = int(match.group(3))
    namespace_after = (int(match.group(5)), int(match.group(6)))
    if mount_id <= 0:
        return None, None, None, f"kernel returned an invalid mount ID for {path!r}"
    if namespace_before != namespace_after or namespace_before[1] <= 0:
        return None, None, None, f"mount namespace changed during stat for {path!r}"
    fields = match.group(4).split()
    if len(fields) != 5:
        return None, None, None, f"GNU stat returned malformed metadata for {path!r}"
    try:
        raw_mode, uid, gid, device, inode = (
            int(fields[0], 16), int(fields[1], 10), int(fields[2], 10),
            int(fields[3], 10), int(fields[4], 10),
        )
    except ValueError:
        return None, None, None, f"GNU stat returned non-numeric metadata for {path!r}"
    if min(raw_mode, uid, gid, device, inode) < 0:
        return None, None, None, f"GNU stat returned negative metadata for {path!r}"
    if stat.S_ISDIR(raw_mode):
        kind = "directory"
    elif stat.S_ISREG(raw_mode):
        kind = "regular"
    else:
        kind = "other"
    return {
        "path": path,
        "kind": kind,
        "mode": stat.S_IMODE(raw_mode),
        "uid": uid,
        "gid": gid,
        "device": device,
        "inode": inode,
        "is_symlink": stat.S_ISLNK(raw_mode),
    }, namespace_before, mount_id, None


def _collect_once(session: VerifiedEngineSession, path: str):
    observations: list[dict[str, Any]] = []
    mount_ids: list[int] = []
    namespace_identity: tuple[int, int] | None = None
    for component_path in _path_chain(path):
        result = session.run_stat_path_snapshot(component_path)
        if (
            not isinstance(result, EngineExecResult)
            or not result.valid
            or result.exit_code != 0
            or bool(result.stderr)
        ):
            diagnostics = (
                result.diagnostics if isinstance(result, EngineExecResult) and result.diagnostics
                else ("Engine stat exec operation did not complete cleanly with exit code zero and empty stderr",)
            )
            return None, None, None, tuple(f"container filesystem: {item}" for item in diagnostics)
        observation, observed_namespace, mount_id, error = _parse_stat_output(result.stdout, component_path)
        if error:
            return None, None, None, (f"container filesystem: {error}",)
        if namespace_identity is None:
            namespace_identity = observed_namespace
        elif observed_namespace != namespace_identity:
            return None, None, None, ("container filesystem mount namespace changed between component stats",)
        observations.append(observation)
        mount_ids.append(mount_id)
        if observation["is_symlink"]:
            return observations, namespace_identity, tuple(mount_ids), ()
        if component_path != path and observation["kind"] != "directory":
            return observations, namespace_identity, tuple(mount_ids), ()
    return observations, namespace_identity, tuple(mount_ids), ()


def _valid_path(path: object) -> bool:
    return (
        isinstance(path, str)
        and path.startswith("/")
        and path != "/"
        and posixpath.normpath(path) == path
        and "\\" not in path
        and all(part not in ("", ".", "..") for part in path.split("/")[1:])
        and not any(ord(char) < 32 or ord(char) == 127 for char in path)
    )


def collect_container_path_on_open_engine_session(
    *,
    session: VerifiedEngineSession,
    path: object,
    expected_uid: int | None = None,
    expected_gid: int | None = None,
    reject_group_world_writable: bool = True,
) -> EngineFilesystemCollectionResult:
    """Collect a container path without closing the caller-owned Engine session."""
    if not _valid_path(path):
        return EngineFilesystemCollectionResult(
            False, getattr(session, "engine_result", None),
            getattr(session, "container_id", None), None,
            ("path must be a normalized absolute non-root POSIX path without control characters",),
        )
    engine_result = getattr(session, "engine_result", None)
    container_id = getattr(session, "container_id", None)
    diagnostics: list[str] = []
    inspection: FilesystemInspection | None = None
    namespace_samples: list[tuple[int, int]] = []
    mount_id_samples: list[tuple[int, ...]] = []
    try:
        version = session.run_stat_version()
        if (
            not isinstance(version, EngineExecResult)
            or not version.valid
            or version.exit_code != 0
            or bool(version.stderr)
        ):
            if isinstance(version, EngineExecResult) and version.diagnostics:
                diagnostics.extend(f"GNU stat capability: {item}" for item in version.diagnostics)
            elif not isinstance(version, EngineExecResult):
                diagnostics.append("GNU stat capability probe returned an invalid result type")
            else:
                diagnostics.append("GNU stat capability probe did not complete cleanly with exit code zero and empty stderr")
        else:
            try:
                version_text = version.stdout.decode("utf-8").splitlines()
            except (UnicodeDecodeError, AttributeError):
                version_text = []
            if not version_text or not version_text[0].startswith(_STAT_VERSION_PREFIX):
                diagnostics.append("container stat is not GNU coreutils; refusing an unverified output contract")

        if not diagnostics:
            first, first_namespace, first_mount_ids, first_errors = _collect_once(session, path)
            diagnostics.extend(first_errors)
            if first is not None and not diagnostics:
                first_inspection = inspect_path_evidence(
                    path, first, expected_uid=expected_uid, expected_gid=expected_gid,
                    reject_group_world_writable=reject_group_world_writable,
                )
                inspection = first_inspection
                if not first_inspection.valid:
                    diagnostics.extend(f"container filesystem: {item}" for item in first_inspection.diagnostics)
            if first is not None and not diagnostics:
                second, second_namespace, second_mount_ids, second_errors = _collect_once(session, path)
                diagnostics.extend(second_errors)
                if second is not None and not diagnostics:
                    if first_namespace is None or second_namespace is None:
                        diagnostics.append("container filesystem component walk lacks a mount namespace identity")
                    elif first_namespace != second_namespace:
                        diagnostics.append("container filesystem mount namespace changed between consecutive component walks")
                    elif first != second:
                        diagnostics.append("container filesystem metadata changed between consecutive component walks")
                    elif first_mount_ids != second_mount_ids:
                        diagnostics.append("container filesystem mount IDs changed between consecutive component walks")
                    else:
                        namespace_samples.extend((first_namespace, second_namespace))
                        mount_id_samples.extend((first_mount_ids, second_mount_ids))
                        inspection = inspect_path_evidence(
                            path, second, expected_uid=expected_uid, expected_gid=expected_gid,
                            reject_group_world_writable=reject_group_world_writable,
                        )
                        if not inspection.valid:
                            diagnostics.extend(f"container filesystem: {item}" for item in inspection.diagnostics)
    except Exception as exc:
        diagnostics.append(f"container filesystem collection failed closed ({type(exc).__name__})")
    return EngineFilesystemCollectionResult(
        not diagnostics and inspection is not None and inspection.valid,
        engine_result, container_id, inspection, tuple(diagnostics), tuple(namespace_samples), tuple(mount_id_samples),
    )


def collect_container_path_over_engine_session(
    *,
    socket_path: object,
    container_id: object,
    path: object,
    expected_uid: int | None = None,
    expected_gid: int | None = None,
    reject_group_world_writable: bool = True,
    session_opener: Callable[..., EngineSessionOpenResult] = open_verified_engine_session,
    session_kwargs: dict[str, Any] | None = None,
) -> EngineFilesystemCollectionResult:
    """Open, collect, and close one verified Engine session."""
    if not _valid_path(path):
        return EngineFilesystemCollectionResult(
            False, None, container_id if isinstance(container_id, str) else None,
            None, ("path must be a normalized absolute non-root POSIX path without control characters",),
        )
    try:
        opened = session_opener(socket_path, container_id, **(session_kwargs or {}))
    except Exception as exc:
        return EngineFilesystemCollectionResult(
            False, None, container_id if isinstance(container_id, str) else None,
            None, (f"Engine session opener failed closed ({type(exc).__name__})",),
        )
    if not isinstance(opened, EngineSessionOpenResult) or not opened.valid or opened.session is None:
        diagnostics = (
            opened.diagnostics if isinstance(opened, EngineSessionOpenResult)
            else ("verified Engine session opener returned an invalid result",)
        )
        return EngineFilesystemCollectionResult(
            False, opened.engine_result if isinstance(opened, EngineSessionOpenResult) else None,
            container_id if isinstance(container_id, str) else None, None,
            tuple(f"Engine session: {item}" for item in diagnostics),
        )

    session = opened.session
    result = collect_container_path_on_open_engine_session(
        session=session, path=path, expected_uid=expected_uid, expected_gid=expected_gid,
        reject_group_world_writable=reject_group_world_writable,
    )
    close_errors: tuple[str, ...] = ()
    try:
        close_errors = session.close()
    except Exception as exc:
        close_errors = (f"Engine session close failed ({type(exc).__name__})",)
    diagnostics = result.diagnostics + tuple(f"Engine session close: {item}" for item in close_errors)
    return EngineFilesystemCollectionResult(
        result.valid and not close_errors, result.engine_result, result.container_id,
        result.inspection, diagnostics, result.mount_namespace_samples, result.mount_id_samples,
    )
