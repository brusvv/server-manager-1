#!/usr/bin/env python3
"""Mocked tests for the read-only Docker NGINX evidence adapter."""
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

def _record(**overrides):
    record = {
        "Id": CONTAINER,
        "State": {"Running": True, "StartedAt": STARTED},
        "RestartCount": 0,
        "Mounts": [{"Type": "bind", "Source": "/srv/server-manager", "Destination": "/etc/nginx/server-manager", "RW": True}],
    }
    record.update(overrides)
    return json.dumps(record)

def _dump():
    return (
        f"# configuration file {ROOT}:\n"
        "events {}\n"
        "stream {\n"
        f"  include {RUNTIME};\n"
        "}\n"
        f"# configuration file {RUNTIME}:\n"
        "server { listen 127.0.0.1:443; }\n"
    )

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

def _ok(stdout):
    return RunResult(True, 0, stdout, "")

def _run(results):
    runner = FakeRunner(results)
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
    def test_valid_read_only_collection(self):
        result, runner = _run([_ok(_record()), _ok(_dump()), _ok(_record())])
        self.assertEqual(result.status, SAFE_TO_CONSIDER)
        self.assertTrue(result.valid)
        self.assertEqual(len(runner.calls), 3)
        self.assertEqual(runner.calls[0][0][0:2], ["docker", "inspect"])
        self.assertEqual(runner.calls[1][0], ["docker", "exec", CONTAINER, "nginx", "-T"])
        self.assertEqual(runner.calls[2][0][0:2], ["docker", "inspect"])
        self.assertTrue(all(call[1] == 20.0 for call in runner.calls))

    def test_rejects_short_or_name_container_selector_before_running(self):
        runner = FakeRunner([])
        result = collect_docker_nginx_evidence(
            expected_container_id="remnawave-nginx",
            expected_host_include_path=HOST,
            expected_runtime_include_path=RUNTIME,
            expected_root_config_path=ROOT,
            candidate_include=CANDIDATE,
            runner=runner,
        )
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(runner.calls, [])

    def test_inspect_failure_blocks_before_exec(self):
        result, runner = _run([RunResult(True, 1, "", "daemon unavailable")])
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(len(runner.calls), 1)
        self.assertIn("inspect", result.diagnostics[0])

    def test_malformed_inspect_json_blocks(self):
        result, runner = _run([_ok("{not-json")])
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(len(runner.calls), 1)

    def test_non_object_inspect_result_blocks(self):
        result, runner = _run([_ok("[]")])
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(len(runner.calls), 1)

    def test_non_running_container_blocks(self):
        record = json.loads(_record())
        record["State"]["Running"] = False
        result, runner = _run([_ok(json.dumps(record))])
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(len(runner.calls), 1)

    def test_container_id_mismatch_blocks(self):
        record = json.loads(_record())
        record["Id"] = "b" * 64
        result, runner = _run([_ok(json.dumps(record))])
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(len(runner.calls), 1)

    def test_missing_mount_list_blocks(self):
        record = json.loads(_record())
        del record["Mounts"]
        result, runner = _run([_ok(json.dumps(record))])
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(len(runner.calls), 1)

    def test_nginx_exec_failure_still_rechecks_container_then_blocks(self):
        result, runner = _run([_ok(_record()), RunResult(True, 1, "", "nginx config failed"), _ok(_record())])
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(len(runner.calls), 3)
        self.assertTrue(any("nginx -T" in item for item in result.diagnostics))

    def test_restart_during_collection_blocks(self):
        after = json.loads(_record())
        after["RestartCount"] = 1
        result, runner = _run([_ok(_record()), _ok(_dump()), _ok(json.dumps(after))])
        self.assertEqual(result.status, BLOCKED)
        self.assertIn("lifecycle changed", result.diagnostics[0])

    def test_start_time_change_during_collection_blocks(self):
        after = json.loads(_record())
        after["State"]["StartedAt"] = "2026-12-14T00:01:00Z"
        result, runner = _run([_ok(_record()), _ok(_dump()), _ok(json.dumps(after))])
        self.assertEqual(result.status, BLOCKED)
        self.assertIn("lifecycle changed", result.diagnostics[0])

    def test_mount_change_during_collection_blocks(self):
        after = json.loads(_record())
        after["Mounts"] = []
        result, runner = _run([_ok(_record()), _ok(_dump()), _ok(json.dumps(after))])
        self.assertEqual(result.status, BLOCKED)
        self.assertIn("mount list changed", result.diagnostics[0])

    def test_post_inspect_failure_blocks_even_if_nginx_dump_was_collected(self):
        result, runner = _run([_ok(_record()), _ok(_dump()), RunResult(True, 1, "", "error")])
        self.assertEqual(result.status, BLOCKED)
        self.assertEqual(len(runner.calls), 3)

    def test_runner_exception_blocks_without_leaking_exception(self):
        result, runner = _run([RuntimeError("boom")])
        self.assertEqual(result.status, BLOCKED)
        self.assertIn("could not be executed", result.diagnostics[0])

    def test_dump_still_passes_through_pure_preflight(self):
        result, runner = _run([_ok(_record()), _ok(_dump()), _ok(_record())])
        self.assertTrue(result.preflight.nginx_inspection.valid)
        self.assertEqual(result.preflight.mapping.runtime_path, RUNTIME)
        self.assertTrue(result.preflight.conflict_inspection.valid)

if __name__ == "__main__":
    unittest.main()
