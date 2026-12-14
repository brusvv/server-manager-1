#!/usr/bin/env python3
"""Mocked tests for the GNU-stat Docker filesystem collector."""
from __future__ import annotations

import unittest

import _loader  # noqa: F401
from run_command import RunResult
from nginx_docker_filesystem import collect_container_path_evidence

CONTAINER = "a" * 64
PATH = "/etc/nginx/stream.conf"
VERSION = "stat (GNU coreutils) 9.4\n"
DIR = "41ed 0 0 2049 2\n"
FILE = "81a4 0 0 2049 12345\n"
SYMLINK = "a1ff 0 0 2049 88\n"
FORMAT = "%f %u %g %d %i"


class FakeRunner:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def __call__(self, argv, timeout):
        self.calls.append((argv, timeout))
        if not self.results:
            raise AssertionError("unexpected extra command")
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def ok(stdout):
    return RunResult(True, 0, stdout, "")


def stats(lines):
    return [ok(VERSION)] + [ok(item) for item in lines]


def run_collector(results, **kwargs):
    runner = FakeRunner(results)
    result = collect_container_path_evidence(
        container_id=CONTAINER, path=PATH, runner=runner, **kwargs
    )
    return result, runner


class TestDockerFilesystemCollector(unittest.TestCase):
    def test_valid_collection_uses_two_identical_component_walks(self):
        result, runner = run_collector(stats([DIR, DIR, DIR, FILE] * 2))
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(result.inspection.path, PATH)
        self.assertEqual(len(runner.calls), 9)
        self.assertEqual(runner.calls[0][0], ["docker", "exec", CONTAINER, "stat", "--version"])
        self.assertEqual(
            runner.calls[1][0],
            ["docker", "exec", CONTAINER, "stat", "-c", FORMAT, "--", "/"],
        )
        self.assertTrue(all(timeout == 20.0 for _, timeout in runner.calls))

    def test_rejects_non_full_container_id_without_commands(self):
        runner = FakeRunner([])
        result = collect_container_path_evidence(
            container_id="nginx", path=PATH, runner=runner
        )
        self.assertFalse(result.valid)
        self.assertEqual(runner.calls, [])

    def test_rejects_non_gnu_stat(self):
        result, runner = run_collector([ok("BusyBox v1.36.1")])
        self.assertFalse(result.valid)
        self.assertIn("not GNU coreutils", result.diagnostics[0])
        self.assertEqual(len(runner.calls), 1)

    def test_stat_version_probe_failure_blocks(self):
        result, runner = run_collector([RunResult(True, 127, "", "not found")])
        self.assertFalse(result.valid)
        self.assertEqual(len(runner.calls), 1)

    def test_missing_component_blocks(self):
        result, runner = run_collector(
            [ok(VERSION), ok(DIR), RunResult(True, 1, "", "No such file")]
        )
        self.assertFalse(result.valid)
        self.assertEqual(len(runner.calls), 3)

    def test_symlink_parent_stops_before_descendant_lookup(self):
        result, runner = run_collector([ok(VERSION), ok(DIR), ok(SYMLINK)])
        self.assertFalse(result.valid)
        self.assertTrue(any("symlink" in item for item in result.diagnostics))
        self.assertEqual(len(runner.calls), 3)

    def test_symlink_leaf_is_rejected(self):
        result, runner = run_collector(
            [ok(VERSION), ok(DIR), ok(DIR), ok(SYMLINK)]
        )
        self.assertFalse(result.valid)
        self.assertEqual(len(runner.calls), 4)

    def test_non_directory_parent_stops_before_descendant_lookup(self):
        result, runner = run_collector(
            [ok(VERSION), ok(DIR), ok(FILE)]
        )
        self.assertFalse(result.valid)
        self.assertEqual(len(runner.calls), 3)

    def test_malformed_stat_output_blocks(self):
        result, runner = run_collector([ok(VERSION), ok("not metadata")])
        self.assertFalse(result.valid)
        self.assertIn("malformed metadata", result.diagnostics[0])

    def test_metadata_change_between_walks_blocks(self):
        result, runner = run_collector(
            stats([DIR, DIR, DIR, FILE, DIR, DIR, DIR, "81a4 0 0 2049 12346\n"])
        )
        self.assertFalse(result.valid)
        self.assertIn("metadata changed", result.diagnostics[0])

    def test_expected_owner_policy_is_applied(self):
        result, runner = run_collector(
            stats([DIR, DIR, DIR, FILE] * 2), expected_uid=123
        )
        self.assertFalse(result.valid)
        self.assertTrue(any("owner UID" in item for item in result.diagnostics))

    def test_invalid_path_is_rejected_before_commands(self):
        runner = FakeRunner([])
        result = collect_container_path_evidence(
            container_id=CONTAINER, path="/etc/../etc/nginx.conf", runner=runner
        )
        self.assertFalse(result.valid)
        self.assertEqual(runner.calls, [])

    def test_runner_exception_fails_closed(self):
        result, runner = run_collector([RuntimeError("boom")])
        self.assertFalse(result.valid)
        self.assertIn("did not complete", result.diagnostics[0])


if __name__ == "__main__":
    unittest.main()
