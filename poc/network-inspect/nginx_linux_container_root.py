#!/usr/bin/env python3
"""Bind a same-session Engine process identity to a pinned Linux container root."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from nginx_linux_engine_session import (
    ContainerProcessIdentity,
    ContainerProcessRevalidationResult,
    EngineExecResult,
    VerifiedEngineSession,
)
from nginx_linux_process_root import ProcessRootHandle, open_process_root_handle


@dataclass(frozen=True)
class ContainerRootOpenResult:
    valid: bool
    container_root: "VerifiedContainerRoot | None"
    diagnostics: tuple[str, ...]


@dataclass(frozen=True)
class ContainerRootRevalidationResult:
    valid: bool
    diagnostics: tuple[str, ...]


def _parse_mount_namespace_identity(result: EngineExecResult) -> tuple[int, int]:
    if not result.valid:
        raise ValueError("Engine mount namespace probe failed: " + "; ".join(result.diagnostics))
    try:
        text = result.stdout.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ValueError("Engine mount namespace identity is not ASCII") from exc
    lines = text.splitlines()
    if len(lines) != 1:
        raise ValueError("Engine mount namespace identity must contain exactly one line")
    fields = lines[0].split()
    if len(fields) != 2 or any(not item.isdigit() for item in fields):
        raise ValueError("Engine mount namespace identity must contain two decimal integers")
    device, inode = (int(item) for item in fields)
    if device < 0 or inode <= 0:
        raise ValueError("Engine mount namespace identity values are invalid")
    return device, inode


class VerifiedContainerRoot:
    """Owns a pinned process root and revalidates it against the same Engine session."""

    def __init__(self, session: VerifiedEngineSession, process_root: ProcessRootHandle):
        self.session = session
        self.process_root = process_root
        self.closed = False

    def revalidate(self) -> ContainerRootRevalidationResult:
        if self.closed:
            return ContainerRootRevalidationResult(False, ("container root handle is closed",))
        errors: list[str] = []
        try:
            self.process_root.revalidate()
            engine_mount_namespace = _parse_mount_namespace_identity(
                self.session.run_mount_namespace_identity()
            )
            if engine_mount_namespace != self.process_root.mount_namespace_identity:
                raise ValueError("container process mount namespace differs from Engine exec namespace")
            inspected: ContainerProcessRevalidationResult = self.session.reinspect_container_process()
            if not inspected.valid:
                raise ValueError("same-session container reinspection failed: " + "; ".join(inspected.diagnostics))
            self.process_root.revalidate()
            engine_mount_namespace_after = _parse_mount_namespace_identity(
                self.session.run_mount_namespace_identity()
            )
            if engine_mount_namespace_after != self.process_root.mount_namespace_identity:
                raise ValueError("container process mount namespace changed during revalidation")
            return ContainerRootRevalidationResult(True, ())
        except Exception as exc:
            errors.append(f"container root revalidation failed closed ({type(exc).__name__}): {exc}")
            try:
                self.close()
            except OSError as close_exc:
                errors.append(f"container root descriptor cleanup failed ({type(close_exc).__name__})")
            return ContainerRootRevalidationResult(False, tuple(errors))

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.process_root.close()

    def __enter__(self) -> "VerifiedContainerRoot":
        if self.closed:
            raise ValueError("container root handle is closed")
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        self.close()
        return False


def open_verified_container_root(
    session: VerifiedEngineSession,
    *,
    process_root_opener: Callable[..., ProcessRootHandle] = open_process_root_handle,
) -> ContainerRootOpenResult:
    """Pin State.Pid only after Engine/collector/procfs namespace binding passed."""
    process_root: ProcessRootHandle | None = None
    try:
        if not isinstance(session, VerifiedEngineSession) or session.closed:
            raise ValueError("an open peer-verified Engine session is required")
        identity: ContainerProcessIdentity = session.container_process_identity
        if identity.container_id != session.container_id:
            raise ValueError("initial inspect identity does not match the session container ID")
        if identity.running is not True:
            raise ValueError("initial inspect container is not running")
        if isinstance(identity.pid, bool) or not isinstance(identity.pid, int) or identity.pid <= 0:
            raise ValueError("initial inspect PID is invalid")
        process_root = process_root_opener(identity.pid, proc_root=session.proc_root)
        engine_mount_namespace = _parse_mount_namespace_identity(
            session.run_mount_namespace_identity()
        )
        if engine_mount_namespace != process_root.mount_namespace_identity:
            raise ValueError("container process mount namespace differs from Engine exec namespace")
        inspected = session.reinspect_container_process()
        if not inspected.valid:
            raise ValueError("same-session container reinspection failed: " + "; ".join(inspected.diagnostics))
        process_root.revalidate()
        engine_mount_namespace_after = _parse_mount_namespace_identity(
            session.run_mount_namespace_identity()
        )
        if engine_mount_namespace_after != process_root.mount_namespace_identity:
            raise ValueError("container process mount namespace changed during acquisition")
        return ContainerRootOpenResult(True, VerifiedContainerRoot(session, process_root), ())
    except Exception as exc:
        if process_root is not None:
            try:
                process_root.close()
            except OSError:
                pass
        return ContainerRootOpenResult(
            False, None,
            (f"verified container root acquisition failed closed ({type(exc).__name__}): {exc}",),
        )
