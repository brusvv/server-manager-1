#!/usr/bin/env python3
"""Mocked tests for the Docker NGINX filesystem-gated runtime adapter."""
from __future__ import annotations

import json
import unittest

import _loader  # noqa: F401
from run_command import RunResult
from nginx_docker_runtime import BLOCKED, SAFE_TO_CONSIDER, collect_docker_nginx_evidence

CONTAINER = "a" * 64
HOST = "/srv/server-manager/stream.conf"
RUNTIME = "/etc/nginx/server-manager/stream.conf"
ROOT = "/etc/nginx/nginx.conf"
CANDIDATE = "server { listen 127.0.0.1:443; }"
STARTED = "2026-12-14T00:00:00.000000000Z"
VERSION = "stat (GNU coreutils) 9.4\n"
DIR = "41ed 0 0 2049 2\n"
FILE = "81a4 0 0 2049 12345\n"
SYMLINK = "a1ff 0 0 2049 88\n"


def _record(**overrides):
    record = {
        "Id": CONTAINER,
        "State": {"Running": True, "StartedAt": STARTED},
        "RestartCount": 0,
        "Mounts": [{
            "Type": "bind",
            "Source": "/srv/server-manager",
            "Destination": "/etc/nginx/server-manager",
            "RW": True,
        }],
    }
    record.update(overrides)
    return json.dumps(record)


def _dump():
    return (
        f"# configuration file {ROOT}:\n"
        "events {}\n"
        "stream {\n"
        f"  include {RUNTIME};\n"
        f"# configuration file {RUNTIME}:\n"
        "server { listen 127.0.0.1:443; }\n"
        "}\n"
    )


def _ok(stdout):
    return RunResult(True, 0, stdout, "")


class FakeRunner:
    def __init__(
        self,
        *,
        inspect_records=None,
        nginx_result=None,
        stat_version=None,
        stat_overrides=None,
        stat_change_after=None,
        inspect_failure_at=None,
    ):
        self.inspect_records = list(inspect_records or [_record(), _record()])
        self.nginx_result = nginx_result if nginx_result is not None else _ok(_dump())
        self.stat_version = stat_version if stat_version is not None else VERSION
        self.stat_overrides = dict(stat_overrides or {})
        self.stat_change_after = stat_change_after
        self.inspect_failure_at = inspect_failure_at
        self.inspect_calls = 0
        self.stat_calls = 0
        self.calls = []

    def __call__(self, argv, timeout):
        self.calls.append((argv, timeout))
        if argv[:2] == ["docker", "inspect"]:
            self.inspect_calls += 1
            if self.inspect_failure_at == self.inspect_calls:
                return RunResult(True, 1, "", "inspect failed")
            if not self.inspect_records:
                raise AssertionError("unexpected extra inspect")
            record = self.inspect_records.pop(0)
            return _ok(record)

        if argv[:4] == ["docker", "exec", CONTAINER, "stat"] and argv[-1] == "--version":
            return _ok(self.stat_version)

        if argv[:4] == ["docker", "exec", CONTAINER, "stat"]:
            self.stat_calls += 1
            path = argv[-1]
            if self.stat_calls in self.stat_overrides:
                return _ok(self.stat_overrides[self.stat_calls])
            if self.stat_change_after is not None and self.stat_calls > self.stat_change_after and path == RUNTIME:
                return _ok("81a4 0 0 2049 54321\n")
            return _ok(FILE if path == RUNTIME else DIR)

        if argv == ["docker", "exec", CONTAINER, "nginx", "-T"]:
            return self.nginx_result

        raise AssertionError(f"unexpected command: {argv!r}")


def _run(runner=None, **runner_kwargs):
    runner = runner or FakeRunner(**runner_kwargs)
    result = collect_docker_nginx_evidence(
        expected_container_id=CONTAINER,
        expected_host_include_path=HOST,
        expected_runtime_include_path=RUNTIME,
        expected_root_config_path=ROOT,
        candidate_include=CANDIDATE,
        runner=runner,
    )
    return result, runner


class TestDockerNginxEvidence(unittest.TestCase):
    def test_valid_read_only_collection_includes_stable_filesystem_evidence(self):
        result, runner = _run()
        self.assertEqual(result.status, SAFE_TO_CONSIDER)
        self.assertTrue(result.valid)
        self.assertEqual(result.preflight.filesystem_inspection.path, RUNTIME)
        self.assertEqual(runner.inspect_calls, 2)
        self.assertEqual(runner.stat_calls, 20)
        self.assertEqual(runner.calls[0][0][:2], ["docker", "inspect"])
        self.assertEqual(runner.calls[-1][0][:2], ["docker", "inspect"])
        self.assertIn(["docker", "exec", CONTAINER, "nginx", "-T"], [x[0] for x in runner.calls])
        self.assertTrue(all(timeout == 20.0 for _, timeout in runner.calls))
        self.assertFalse(any("sh" in call[0] for call in runner.calls))

    def test_rejects_short_or_name_container_selector_before_running(self):
        runner = FakeRunner()
        result = collect_docker_nginx_evidence(
            expected_container_id="nginx",
            expected_host_include_path=HOST,
            expected_runtime_include_path=RUNTIME,
            expected_root_config_path=ROOT,
            candidate_include=CANDIDATE,
            runner=runner,
        )
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(runner.calls, [])

    def test_inspect_failure_blocks_before_exec(self):
        runner = FakeRunner(inspect_failure_at=1)
        result, runner = _run(runner)
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(len(runner.calls), 1)

    def test_malformed_inspect_json_blocks(self):
        runner = FakeRunner(inspect_records=["{not-json"])
        result, runner = _run(runner)
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(len(runner.calls), 1)

    def test_non_object_inspect_result_blocks(self):
        runner = FakeRunner(inspect_records=["[]"])
        result, runner = _run(runner)
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(len(runner.calls), 1)

    def test_non_running_container_blocks(self):
        record = json.loads(_record())
        record["State"]["Running"] = False
        result, runner = _run(inspect_records=[json.dumps(record)])
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(len(runner.calls), 1)

    def test_container_id_mismatch_blocks(self):
        record = json.loads(_record())
        record["Id"] = "b" * 64
        result, runner = _run(inspect_records=[json.dumps(record)])
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(len(runner.calls), 1)

    def test_missing_mount_list_blocks(self):
        record = json.loads(_record())
        del record["Mounts"]
        result, runner = _run(inspect_records=[json.dumps(record)])
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(len(runner.calls), 1)

    def test_non_gnu_stat_blocks_before_nginx_dump(self):
        result, runner = _run(stat_version="BusyBox v1.36.1\n")
        self.assertEqual(result.status, BLOCKED)
        self.assertFalse(any(call[0][-2:] == ["nginx", "-T"] for call in runner.calls))

    def test_symlink_component_blocks_before_descendant_or_nginx_lookup(self):
        runner = FakeRunner(stat_overrides={2: SYMLINK})
        result, runner = _run(runner)
        self.assertEqual(result.status, BLOCKED)
        self.assertFalse(any(call[0][-2:] == ["nginx", "-T"] for call in runner.calls))
        self.assertEqual(runner.stat_calls, 2)

    def test_filesystem_change_across_nginx_dump_blocks(self):
        result, runner = _run(stat_change_after=10)
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("metadata changed across nginx -T" in item for item in result.diagnostics))

    def test_nginx_exec_failure_still_rechecks_filesystem_and_container(self):
        runner = FakeRunner(nginx_result=RunResult(True, 1, "", "nginx config failed"))
        result, runner = _run(runner)
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(runner.inspect_calls, 2)
        self.assertEqual(runner.stat_calls, 20)
        self.assertTrue(any("nginx -T" in item for item in result.diagnostics))

    def test_restart_during_collection_blocks(self):
        after = json.loads(_record())
        after["RestartCount"] = 1
        result, runner = _run(inspect_records=[_record(), json.dumps(after)])
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("lifecycle changed" in item for item in result.diagnostics))

    def test_start_time_change_during_collection_blocks(self):
        after = json.loads(_record())
        after["State"]["StartedAt"] = "2026-12-14T00:01:00Z"
        result, runner = _run(inspect_records=[_record(), json.dumps(after)])
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("lifecycle changed" in item for item in result.diagnostics))

    def test_mount_change_during_collection_blocks(self):
        after = json.loads(_record())
        after["Mounts"] = []
        result, runner = _run(inspect_records=[_record(), json.dumps(after)])
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(any("mount list changed" in item for item in result.diagnostics))

    def test_post_inspect_failure_blocks_after_evidence_collection(self):
        runner = FakeRunner(inspect_failure_at=2)
        result, runner = _run(runner)
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(runner.stat_calls, 20)

    def test_runner_exception_blocks_without_leaking_exception(self):
        class RaisingRunner:
            def __call__(self, argv, timeout):
                raise RuntimeError("boom")
        result, runner = _run(RaisingRunner())
        self.assertEqual(result.status, BLOCKED)
        self.assertTrue(result.diagnostics)


if __name__ == "__main__":
    unittest.main()
