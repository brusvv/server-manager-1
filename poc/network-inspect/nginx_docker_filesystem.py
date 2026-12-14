#!/usr/bin/env python3
"""Read-only Docker container filesystem evidence collector.

Requires GNU coreutils stat inside the target container. Commands use argv
arrays and a full immutable container ID; no shell is invoked.
"""
from __future__ import annotations

import posixpath
import re
import stat
from dataclasses import dataclass
from typing import Any, Callable

import run_command
from nginx_filesystem_inspector import FilesystemInspection, inspect_path_evidence

_CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_TIMEOUT_SECONDS = 20.0
_STAT_FORMAT = "%f %u %g %d %i"


@dataclass(frozen=True)
class ContainerFilesystemCollection:
    valid: bool
    container_id: str | None
    inspection: FilesystemInspection | None
    diagnostics: tuple[str, ...]


def _blocked(message: str, container_id: str | None = None) -> ContainerFilesystemCollection:
    return ContainerFilesystemCollection(False, container_id, None, (message,))


def _path_chain(path: str) -> tuple[str, ...]:
    parts = path.strip("/").split("/")
    return ("/",) + tuple(
        "/" + "/".join(parts[:index]) for index in range(1, len(parts) + 1)
    )


def _run(runner: Callable[..., Any], argv: list[str]) -> Any:
    try:
        return runner(argv, timeout=_TIMEOUT_SECONDS)
    except Exception:
        return None


def _command_error(result: Any, label: str) -> str | None:
    if result is None or not getattr(result, "ok", False):
        reason = getattr(result, "reason", None) if result is not None else "runner_error"
        return f"{label} did not complete (reason={reason!r})"
    if getattr(result, "returncode", None) != 0:
        stderr = str(getattr(result, "stderr", "") or "").strip()
        return f"{label} failed (exit={getattr(result, 'returncode', None)!r}): {stderr}"
    return None


def _parse_stat_line(stdout: object, path: str) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(stdout, str):
        return None, f"GNU stat returned non-text output for {path!r}"
    lines = stdout.splitlines()
    if len(lines) != 1:
        return None, f"GNU stat must return exactly one metadata line for {path!r}"
    fields = lines[0].split()
    if len(fields) != 5:
        return None, f"GNU stat returned malformed metadata for {path!r}"
    try:
        raw_mode, uid, gid, device, inode = (
            int(fields[0], 16),
            int(fields[1], 10),
            int(fields[2], 10),
            int(fields[3], 10),
            int(fields[4], 10),
        )
    except ValueError:
        return None, f"GNU stat returned non-numeric metadata for {path!r}"
    if min(raw_mode, uid, gid, device, inode) < 0:
        return None, f"GNU stat returned negative metadata for {path!r}"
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
    }, None


def _collect_once(
    container_id: str,
    path: str,
    runner: Callable[..., Any],
) -> tuple[list[dict[str, Any]] | None, str | None]:
    observations: list[dict[str, Any]] = []
    for component_path in _path_chain(path):
        result = _run(
            runner,
            [
                "docker", "exec", container_id,
                "stat", "-c", _STAT_FORMAT, "--", component_path,
            ],
        )
        error = _command_error(result, f"container stat for {component_path!r}")
        if error:
            return None, error
        observation, error = _parse_stat_line(
            getattr(result, "stdout", None), component_path
        )
        if error:
            return None, error
        observations.append(observation)
        # Stop immediately at a symlink. Never issue a stat for a descendant
        # path after a symlink component has been observed.
        if observation["is_symlink"]:
            return observations, None
        if component_path != path and observation["kind"] != "directory":
            return observations, None
    return observations, None


def collect_container_path_evidence(
    *,
    container_id: object,
    path: object,
    expected_uid: int | None = None,
    expected_gid: int | None = None,
    reject_group_world_writable: bool = True,
    runner: Callable[..., Any] = run_command.run,
) -> ContainerFilesystemCollection:
    """Collect two matching no-follow component walks inside one container.

    GNU stat is capability-probed rather than assumed. Every path component
    is inspected as the final operand of a separate stat command; collection
    stops on a symlink or non-directory parent. Two complete walks must match.
    """
    if not isinstance(container_id, str) or not _CONTAINER_ID_RE.fullmatch(container_id):
        return _blocked("container_id must be a full lowercase 64-character Docker ID")
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or path == "/"
        or posixpath.normpath(path) != path
        or "\\" in path
        or any(part in (".", "..") for part in path.split("/"))
    ):
        return _blocked("path must be a normalized absolute non-root POSIX path", container_id)

    version = _run(runner, ["docker", "exec", container_id, "stat", "--version"])
    error = _command_error(version, "GNU stat capability probe")
    if error:
        return _blocked(error, container_id)
    version_stdout = getattr(version, "stdout", "")
    if not isinstance(version_stdout, str) or not version_stdout.splitlines():
        return _blocked("stat --version returned no version identity", container_id)
    if not version_stdout.splitlines()[0].startswith("stat (GNU coreutils)"):
        return _blocked("container stat is not GNU coreutils; refusing an unverified output contract", container_id)

    first, error = _collect_once(container_id, path, runner)
    if error:
        return _blocked(error, container_id)
    if first is None:
        return _blocked("first container filesystem collection returned no evidence", container_id)
    first_inspection = inspect_path_evidence(
        path, first,
        expected_uid=expected_uid,
        expected_gid=expected_gid,
        reject_group_world_writable=reject_group_world_writable,
    )
    if not first_inspection.valid:
        return ContainerFilesystemCollection(
            False, container_id, first_inspection, first_inspection.diagnostics
        )

    second, error = _collect_once(container_id, path, runner)
    if error:
        return _blocked(error, container_id)
    if second is None:
        return _blocked("second container filesystem collection returned no evidence", container_id)
    if first != second:
        return _blocked("container filesystem metadata changed between consecutive component walks", container_id)

    inspection = inspect_path_evidence(
        path, second,
        expected_uid=expected_uid,
        expected_gid=expected_gid,
        reject_group_world_writable=reject_group_world_writable,
    )
    return ContainerFilesystemCollection(
        inspection.valid, container_id, inspection, inspection.diagnostics
    )
