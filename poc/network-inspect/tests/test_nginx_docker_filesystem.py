#!/usr/bin/env python3
"""Mocked tests for the GNU-stat Docker filesystem collector."""
from __future__ import annotations

import unittest

import _loader  # noqa: F401
from run_command import RunResult
from nginx_filesystem_collector import collect_path_evidence
from nginx_docker_filesystem import BLOCKED if False else collect_container_path_evidence
