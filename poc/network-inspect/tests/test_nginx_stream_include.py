#!/usr/bin/env python3
"""Contract tests for the separate NGINX stream-context include prototype."""

from __future__ import annotations

import unittest

import _loader  # noqa: F401

import plan_ir
import renderers.nginx as nginx_renderer
from executors.nginx import NginxExecutor


def _service(service_id, sni, backend_port):
    return plan_ir.build_service_entry(
        service_id, "colocated", "create", "none",
        plan_ir.build_listener("tcp", "203.0.113.10", 443),
        plan_ir.build_routing("sni", [sni]), [], "not_supported",
        plan_ir.build_backend("tcp", backend_port),
    )


def _plan():
    return plan_ir.assemble([plan_ir.build_group("SHARED_TCP_SNI", "nginx", [
        _service("alpha", "alpha.example.com", 8443),
        _service("beta", "beta.example.com", 9443),
    ])])


class TestStreamIncludeRenderer(unittest.TestCase):
    def test_include_is_directives_only_and_has_distinct_identity(self):
        result = nginx_renderer.render_stream_include(_plan())
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(len(result.artifacts), 1)
        artifact = result.artifacts[0]
        self.assertEqual(artifact.artifact_id, "nginx:stream-include")
        self.assertEqual(artifact.target_kind, "nginx_stream_include")
        self.assertEqual(artifact.target_name, "stream-include")
        self.assertNotIn("stream {", artifact.content)
        self.assertFalse(artifact.content.lstrip().startswith("}"))
        self.assertIn("map $ssl_preread_server_name", artifact.content)
        self.assertIn("upstream alpha", artifact.content)
        self.assertIn("upstream beta", artifact.content)
        self.assertIn("listen 203.0.113.10:443;", artifact.content)

    def test_legacy_full_stream_contract_is_unchanged(self):
        full = nginx_renderer.render(_plan())
        include = nginx_renderer.render_stream_include(_plan())
        self.assertTrue(full.valid)
        self.assertEqual(full.artifacts[0].target_kind, "nginx_stream")
        self.assertEqual(full.artifacts[0].target_name, "stream")
        self.assertTrue(full.artifacts[0].content.startswith("stream {\n"))
        self.assertTrue(full.artifacts[0].content.endswith("}\n"))
        self.assertEqual(
            include.artifacts[0].content,
            full.artifacts[0].content[len("stream {\n"):-len("}\n")],
        )

    def test_invalid_plan_does_not_produce_include_artifact(self):
        result = nginx_renderer.render_stream_include({"schema_version": "wrong", "groups": []})
        self.assertFalse(result.valid)
        self.assertEqual(result.artifacts, [])
        self.assertIn("unsupported_schema_version", [d.code for d in result.diagnostics])

    def test_include_rendering_is_deterministic(self):
        first = nginx_renderer.render_stream_include(_plan())
        second = nginx_renderer.render_stream_include(_plan())
        self.assertEqual(first.as_dict(), second.as_dict())
        self.assertEqual(first.artifacts[0].content, second.artifacts[0].content)

    def test_current_executor_fails_closed_for_new_artifact_kind(self):
        artifact = nginx_renderer.render_stream_include(_plan()).artifacts[0]
        diagnostics = NginxExecutor().structural_preflight((artifact,))
        self.assertIn("unsupported_artifact_kind", [d.code for d in diagnostics])
        self.assertNotIn("nginx_stream_include", NginxExecutor.supported_target_kinds)


if __name__ == "__main__":
    unittest.main()
