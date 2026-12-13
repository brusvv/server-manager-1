#!/usr/bin/env python3
"""Tests for conservative active/candidate NGINX stream collision checks."""
from __future__ import annotations
import unittest
import _loader  # noqa: F401
from nginx_stream_conflicts import inspect_stream_conflicts

ROOT = "/etc/nginx/nginx.conf"

def _active(stream_body, other=""):
    return (f"# configuration file {ROOT}:\n"
            "events {}\n"
            f"{other}"
            "stream {\n" + stream_body + "\n}\n")

def _candidate(body):
    return body

class TestNginxStreamConflicts(unittest.TestCase):
    def test_disjoint_listen_and_symbols_are_accepted(self):
        active = _active(
            "  map $sni $existing_route { default old; }\n"
            "  upstream old_backend { server 127.0.0.1:8000; }\n"
            "  server { listen 127.0.0.1:443; }\n")
        candidate = _candidate(
            "map $sni $new_route { default new; }\n"
            "upstream new_backend { server 127.0.0.1:9000; }\n"
            "server { listen 127.0.0.2:443; }\n")
        result = inspect_stream_conflicts(active, candidate)
        self.assertTrue(result.valid, result.diagnostics + result.conflicts)

    def test_exact_listen_endpoint_collision_is_rejected(self):
        result = inspect_stream_conflicts(
            _active("server { listen 203.0.113.10:443; }"),
            "server { listen 203.0.113.10:443; }")
        self.assertFalse(result.valid)
        self.assertTrue(any("listen collision" in item for item in result.conflicts))

    def test_wildcard_listen_collides_with_specific_address(self):
        result = inspect_stream_conflicts(
            _active("server { listen 443; }"),
            "server { listen 203.0.113.10:443; }")
        self.assertTrue(any("listen collision" in item for item in result.conflicts))

    def test_specific_address_does_not_collide_with_other_specific_address(self):
        result = inspect_stream_conflicts(
            _active("server { listen 203.0.113.10:443; }"),
            "server { listen 203.0.113.11:443; }")
        self.assertTrue(result.valid, result.diagnostics + result.conflicts)

    def test_same_port_udp_and_tcp_are_distinct(self):
        result = inspect_stream_conflicts(
            _active("server { listen 443 udp; }"),
            "server { listen 443; }")
        self.assertTrue(result.valid, result.diagnostics + result.conflicts)

    def test_duplicate_candidate_listeners_are_rejected(self):
        result = inspect_stream_conflicts(
            _active(""),
            "server { listen 203.0.113.10:443; }\n"
            "server { listen 203.0.113.10:443; }")
        self.assertFalse(result.valid)
        self.assertTrue(any("duplicate candidate listen" in item for item in result.conflicts))

    def test_renderer_output_is_accepted_by_collision_inspector(self):
        import plan_ir
        import renderers.nginx as nginx_renderer

        def service(service_id, sni, backend_port):
            return plan_ir.build_service_entry(
                service_id, "colocated", "create", "none",
                plan_ir.build_listener("tcp", "203.0.113.10", 443),
                plan_ir.build_routing("sni", [sni]), [], "not_supported",
                plan_ir.build_backend("tcp", backend_port))

        plan = plan_ir.assemble([plan_ir.build_group("SHARED_TCP_SNI", "nginx", [
            service("alpha", "alpha.example.com", 8443),
            service("beta", "beta.example.com", 9443),
        ])])
        rendered = nginx_renderer.render_stream_include(plan)
        self.assertTrue(rendered.valid, rendered.diagnostics)
        result = inspect_stream_conflicts(_active(""), rendered.artifacts[0].content)
        self.assertTrue(result.valid, result.diagnostics + result.conflicts)
        collision = inspect_stream_conflicts(
            _active("server { listen 203.0.113.10:443; }"),
            rendered.artifacts[0].content)
        self.assertTrue(any("listen collision" in item for item in collision.conflicts))

    def test_replacement_excludes_only_exact_managed_source(self):
        active = (
            f"# configuration file {ROOT}:\\n"
            "stream { server { listen 203.0.113.10:443; } }\\n"
            "# configuration file /etc/nginx/server-manager/stream.conf:\\n"
            "stream { server { listen 127.0.0.1:443; } }\\n"
        )
        result = inspect_stream_conflicts(
            active,
            "server { listen 127.0.0.1:443; }",
            exclude_source_file="/etc/nginx/server-manager/stream.conf",
        )
        self.assertTrue(result.valid, result.diagnostics + result.conflicts)
        self.assertEqual(
            [item.address for item in result.active_symbols.listens],
            ["203.0.113.10"],
        )

    def test_map_variable_collision_is_rejected(self):
        result = inspect_stream_conflicts(
            _active("map $ssl_preread_server_name $backend_shared { default old; }"),
            "map $ssl_preread_server_name $backend_shared { default new; }")
        self.assertTrue(any("map variable collision" in item for item in result.conflicts))

    def test_upstream_name_collision_is_rejected(self):
        result = inspect_stream_conflicts(
            _active("upstream app_backend { server 127.0.0.1:8000; }"),
            "upstream app_backend { server 127.0.0.1:9000; }")
        self.assertTrue(any("upstream name collision" in item for item in result.conflicts))

    def test_symbols_in_http_context_are_not_stream_collisions(self):
        other = ("http {\n"
                 "  map $host $backend_shared { default old; }\n"
                 "  upstream app_backend { server 127.0.0.1:8000; }\n"
                 "  server { listen 203.0.113.10:443; }\n"
                 "}\n")
        result = inspect_stream_conflicts(
            _active("server { listen 127.0.0.1:443; }", other),
            "map $ssl_preread_server_name $backend_shared { default new; }\n"
            "upstream app_backend { server 127.0.0.1:9000; }\n"
            "server { listen 203.0.113.10:443; }")
        self.assertTrue(result.valid, result.diagnostics + result.conflicts)

    def test_unresolved_hostname_is_conservatively_wildcard(self):
        result = inspect_stream_conflicts(
            _active("server { listen nginx.internal:443; }"),
            "server { listen 203.0.113.10:443; }")
        self.assertTrue(any("listen collision" in item for item in result.conflicts))

    def test_ipv6_wildcard_conservatively_overlaps_ipv4_listener(self):
        result = inspect_stream_conflicts(
            _active("server { listen [::]:443; }"),
            "server { listen 203.0.113.10:443; }")
        self.assertTrue(any("listen collision" in item for item in result.conflicts))

    def test_duplicate_candidate_symbols_are_rejected(self):
        result = inspect_stream_conflicts(
            _active(""),
            "map $sni $same { default a; }\n"
            "map $host $same { default b; }")
        self.assertTrue(any("duplicate candidate map variable" in item for item in result.conflicts))

    def test_malformed_candidate_fails_closed(self):
        result = inspect_stream_conflicts(
            _active(""),
            "server { listen 443;")
        self.assertFalse(result.valid)
        self.assertTrue(result.diagnostics)

    def test_candidate_cannot_close_parent_stream_context(self):
        result = inspect_stream_conflicts(_active(""), "}")
        self.assertFalse(result.valid)
        self.assertTrue(any("closes its enclosing" in item for item in result.diagnostics))

    def test_unparseable_listen_port_fails_closed(self):
        result = inspect_stream_conflicts(
            _active("server { listen 443; }"),
            "server { listen example:service; }")
        self.assertFalse(result.valid)
        self.assertTrue(any("non-numeric listen port" in item for item in result.diagnostics))

if __name__ == "__main__":
    unittest.main()
