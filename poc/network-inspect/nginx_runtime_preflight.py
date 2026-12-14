#!/usr/bin/env python3
"""Read-only orchestration contract for NGINX runtime preflight evidence.

All runtime observations are supplied by the caller. This module never runs
Docker or NGINX commands and never accesses or mutates the filesystem.
A successful result is not authorization to apply configuration.
"""
from __future__ import annotations

import posixpath
from dataclasses import dataclass

from nginx_config_inspector import NginxDumpInspection, inspect_nginx_dump
from nginx_filesystem_inspector import FilesystemInspection
from nginx_mount_mapping import BindMountMapping, resolve_bind_mount_mapping
from nginx_stream_conflicts import StreamConflictResult, inspect_stream_conflicts

SAFE_TO_CONSIDER = "SAFE_TO_CONSIDER"
BLOCKED = "BLOCKED"


@dataclass(frozen=True)
class RuntimePreflightResult:
    status: str
    container_id: str | None
    mapping: BindMountMapping | None
    nginx_inspection: NginxDumpInspection | None
    filesystem_inspection: FilesystemInspection | None
    conflict_inspection: StreamConflictResult | None
    diagnostics: tuple[str, ...]

    @property
    def valid(self) -> bool:
        """Whether every narrow preflight check passed."""
        return self.status == SAFE_TO_CONSIDER


def _valid_absolute_path(value: object) -> bool:
    return (
        isinstance(value, str)
        and value.startswith("/")
        and value != "/"
        and posixpath.normpath(value) == value
        and "\\" not in value
        and all(part not in (".", "..") for part in value.split("/"))
    )


def inspect_runtime_preflight(
    *,
    actual_container_id: object,
    expected_container_id: object,
    mounts: object,
    nginx_test_exit_code: object,
    nginx_test_stdout: object,
    expected_host_include_path: str,
    expected_runtime_include_path: str,
    expected_root_config_path: str,
    candidate_include: str,
    container_filesystem_inspection: object,
) -> RuntimePreflightResult:
    """Combine caller-supplied Docker, filesystem, and nginx -T evidence.

    A valid filesystem inspection must have been collected from the same
    container and must describe the exact expected runtime include path.
    This pure function checks its validity/path association; freshness and
    container lifecycle are the adapter's responsibility.

    SAFE_TO_CONSIDER means only that these limited checks passed. It does not
    authorize writes, backups, reloads, or rollback.
    """
    diagnostics: list[str] = []
    container_id: str | None = None
    conflict_inspection: StreamConflictResult | None = None
    filesystem_inspection: FilesystemInspection | None = None

    if not isinstance(candidate_include, str) or not candidate_include.strip():
        diagnostics.append("candidate include: non-empty rendered stream include is required")

    if not isinstance(actual_container_id, str) or not actual_container_id.strip():
        diagnostics.append("container identity: actual container ID is missing")
    else:
        container_id = actual_container_id.strip()

    if not isinstance(expected_container_id, str) or not expected_container_id.strip():
        diagnostics.append("container identity: expected container ID is missing")
    elif container_id is not None and container_id != expected_container_id.strip():
        diagnostics.append("container identity: actual container ID does not match expected container ID")

    if not _valid_absolute_path(expected_root_config_path):
        diagnostics.append("expected root config path must be a normalized absolute non-root path")

    if not _valid_absolute_path(expected_runtime_include_path):
        diagnostics.append("expected runtime include path must be a normalized absolute non-root path")

    if not isinstance(container_filesystem_inspection, FilesystemInspection):
        diagnostics.append("container filesystem: validated filesystem inspection is required")
    else:
        filesystem_inspection = container_filesystem_inspection
        if not filesystem_inspection.valid:
            diagnostics.extend(
                f"container filesystem: {item}"
                for item in filesystem_inspection.diagnostics
            )
        if filesystem_inspection.path != expected_runtime_include_path:
            diagnostics.append(
                "container filesystem: inspected path does not match expected runtime include path"
            )

    mapping_result = resolve_bind_mount_mapping(
        expected_host_include_path,
        expected_runtime_include_path,
        mounts,
    )
    if not mapping_result.valid:
        diagnostics.extend(f"mount mapping: {item}" for item in mapping_result.diagnostics)

    inspection: NginxDumpInspection | None = None
    if isinstance(nginx_test_exit_code, bool) or not isinstance(nginx_test_exit_code, int):
        diagnostics.append("nginx -T: exit code must be an integer")
    elif nginx_test_exit_code != 0:
        diagnostics.append(f"nginx -T: command failed with exit code {nginx_test_exit_code}")
    elif not isinstance(nginx_test_stdout, str) or not nginx_test_stdout.strip():
        diagnostics.append("nginx -T: successful command returned empty stdout")
    else:
        inspection = inspect_nginx_dump(
            nginx_test_stdout,
            expected_runtime_include_path,
        )
        if not inspection.valid:
            diagnostics.extend(f"nginx -T inspection: {item}" for item in inspection.diagnostics)
        elif inspection.matching_includes[0].source_file != expected_root_config_path:
            diagnostics.append(
                "nginx -T: managed include is declared by "
                f"{inspection.matching_includes[0].source_file!r}, "
                f"not expected root config {expected_root_config_path!r}"
            )

        if isinstance(candidate_include, str) and candidate_include.strip() and inspection.valid:
            conflict_inspection = inspect_stream_conflicts(
                nginx_test_stdout,
                candidate_include,
                exclude_source_file=expected_runtime_include_path,
            )
            if not conflict_inspection.valid:
                diagnostics.extend(
                    f"stream collision inspection: {item}"
                    for item in conflict_inspection.diagnostics
                )
                diagnostics.extend(
                    f"stream collision: {item}"
                    for item in conflict_inspection.conflicts
                )

    if diagnostics:
        return RuntimePreflightResult(
            BLOCKED, container_id, mapping_result.mapping, inspection,
            filesystem_inspection, conflict_inspection, tuple(diagnostics)
        )
    return RuntimePreflightResult(
        SAFE_TO_CONSIDER, container_id, mapping_result.mapping, inspection,
        filesystem_inspection, conflict_inspection, ()
    )
