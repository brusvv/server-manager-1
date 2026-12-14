#!/usr/bin/env python3
"""Read-only Docker adapter for collecting NGINX runtime evidence.

Commands are passed as argv arrays; no shell is used. The adapter checks
container identity/lifecycle and mount stability around filesystem evidence
collection and nginx -T. It never mutates files or container state.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Callable, Any

import run_command
from nginx_docker_filesystem import collect_container_path_evidence
from nginx_runtime_preflight import (
    BLOCKED, SAFE_TO_CONSIDER, RuntimePreflightResult, inspect_runtime_preflight,
)

_CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_DOCKER_TIMEOUT_SECONDS = 20.0


@dataclass(frozen=True)
class DockerRuntimeResult:
    status: str
    preflight: RuntimePreflightResult | None
    container_id: str | None
    diagnostics: tuple[str, ...]

    @property
    def valid(self) -> bool:
        return (
            self.status == SAFE_TO_CONSIDER
            and self.preflight is not None
            and self.preflight.valid
        )


def _blocked(message: str, container_id: str | None = None) -> DockerRuntimeResult:
    return DockerRuntimeResult(BLOCKED, None, container_id, (message,))


def _run(runner: Callable[..., Any], argv: list[str]) -> Any:
    try:
        return runner(argv, timeout=_DOCKER_TIMEOUT_SECONDS)
    except Exception:
        return None


def _inspect_record(result: Any, phase: str) -> tuple[dict | None, str | None]:
    if result is None:
        return None, f"Docker inspect ({phase}) could not be executed"
    if not getattr(result, "ok", False):
        reason = getattr(result, "reason", None)
        return None, f"Docker inspect ({phase}) did not complete (reason={reason!r})"
    if getattr(result, "returncode", None) != 0:
        stderr = str(getattr(result, "stderr", "") or "").strip()
        return None, f"Docker inspect ({phase}) failed (exit={getattr(result, 'returncode', None)!r}): {stderr}"
    stdout = getattr(result, "stdout", None)
    if not isinstance(stdout, str) or not stdout.strip():
        return None, f"Docker inspect ({phase}) returned empty output"
    try:
        record = json.loads(stdout)
    except (TypeError, ValueError):
        return None, f"Docker inspect ({phase}) returned invalid JSON"
    if not isinstance(record, dict):
        return None, f"Docker inspect ({phase}) must return exactly one container object"
    return record, None


def _validate_snapshot(record: dict, expected_id: str, phase: str) -> tuple[dict | None, str | None]:
    actual_id = record.get("Id")
    if not isinstance(actual_id, str) or not _CONTAINER_ID_RE.fullmatch(actual_id):
        return None, f"Docker inspect ({phase}) did not return a full 64-character container ID"
    if actual_id != expected_id:
        return None, f"Docker inspect ({phase}) returned a different container ID"
    state = record.get("State")
    if not isinstance(state, dict) or state.get("Running") is not True:
        return None, f"Docker container is not confirmed running during {phase}"
    started_at = state.get("StartedAt")
    if not isinstance(started_at, str) or not started_at.strip() or started_at.startswith("0001-"):
        return None, f"Docker inspect ({phase}) has no valid container StartedAt value"
    restart_count = record.get("RestartCount")
    if isinstance(restart_count, bool) or not isinstance(restart_count, int) or restart_count < 0:
        return None, f"Docker inspect ({phase}) has an invalid RestartCount"
    mounts = record.get("Mounts")
    if not isinstance(mounts, list):
        return None, f"Docker inspect ({phase}) has no valid Mounts list"
    return {
        "id": actual_id,
        "started_at": started_at,
        "restart_count": restart_count,
        "mounts": mounts,
    }, None


def collect_docker_nginx_evidence(
    *,
    expected_container_id: str,
    expected_host_include_path: str,
    expected_runtime_include_path: str,
    expected_root_config_path: str,
    candidate_include: str,
    runner: Callable[..., Any] = run_command.run,
) -> DockerRuntimeResult:
    """Collect inspect / filesystem / nginx -T / filesystem / inspect evidence.

    The same full container ID is used for every Docker command. Container
    lifecycle and mount metadata must remain stable across both filesystem
    collections and nginx -T. Each filesystem collection itself requires two
    identical GNU-stat component walks.
    """
    if not isinstance(expected_container_id, str) or not _CONTAINER_ID_RE.fullmatch(expected_container_id):
        return _blocked("expected_container_id must be a full lowercase 64-character Docker container ID")

    inspect_argv = [
        "docker", "inspect", "--type", "container", "--format",
        "{{json .}}", expected_container_id,
    ]
    before_result = _run(runner, inspect_argv)
    before_record, error = _inspect_record(before_result, "before filesystem evidence")
    if error:
        return _blocked(error)
    before, error = _validate_snapshot(before_record, expected_container_id, "before filesystem evidence")
    if error:
        return _blocked(error)

    filesystem_before = collect_container_path_evidence(
        container_id=expected_container_id,
        path=expected_runtime_include_path,
        runner=runner,
    )
    if not filesystem_before.valid or filesystem_before.inspection is None:
        return _blocked(
            "container filesystem before nginx -T: "
            + "; ".join(filesystem_before.diagnostics),
            expected_container_id,
        )

    nginx_argv = ["docker", "exec", expected_container_id, "nginx", "-T"]
    nginx_result = _run(runner, nginx_argv)

    filesystem_after = collect_container_path_evidence(
        container_id=expected_container_id,
        path=expected_runtime_include_path,
        runner=runner,
    )

    after_result = _run(runner, inspect_argv)
    after_record, error = _inspect_record(after_result, "after runtime evidence")
    if error:
        return _blocked(error, expected_container_id)
    after, error = _validate_snapshot(after_record, expected_container_id, "after runtime evidence")
    if error:
        return _blocked(error, expected_container_id)

    if (
        before["id"] != after["id"]
        or before["started_at"] != after["started_at"]
        or before["restart_count"] != after["restart_count"]
    ):
        return _blocked(
            "Docker container identity/lifecycle changed while runtime evidence was collected",
            expected_container_id,
        )
    if before["mounts"] != after["mounts"]:
        return _blocked(
            "Docker container mount list changed while runtime evidence was collected",
            expected_container_id,
        )
    if not filesystem_after.valid or filesystem_after.inspection is None:
        return _blocked(
            "container filesystem after nginx -T: "
            + "; ".join(filesystem_after.diagnostics),
            expected_container_id,
        )
    if (
        filesystem_before.inspection.components
        != filesystem_after.inspection.components
    ):
        return _blocked(
            "container filesystem metadata changed across nginx -T evidence collection",
            expected_container_id,
        )
    if nginx_result is None or not getattr(nginx_result, "ok", False):
        reason = getattr(nginx_result, "reason", None) if nginx_result is not None else "runner_error"
        return _blocked(
            f"docker exec nginx -T did not complete (reason={reason!r})",
            expected_container_id,
        )

    preflight = inspect_runtime_preflight(
        actual_container_id=after["id"],
        expected_container_id=expected_container_id,
        mounts=after["mounts"],
        nginx_test_exit_code=getattr(nginx_result, "returncode", None),
        nginx_test_stdout=getattr(nginx_result, "stdout", ""),
        expected_host_include_path=expected_host_include_path,
        expected_runtime_include_path=expected_runtime_include_path,
        expected_root_config_path=expected_root_config_path,
        candidate_include=candidate_include,
        container_filesystem_inspection=filesystem_after.inspection,
    )
    return DockerRuntimeResult(
        preflight.status, preflight, expected_container_id, preflight.diagnostics
    )
