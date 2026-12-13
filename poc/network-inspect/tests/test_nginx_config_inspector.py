#!/usr/bin/env python3
"""Tests for the pure, read-only nginx -T dump inspector."""

from __future__ import annotations

import unittest

import _loader  # noqa: F401
from nginx_config_inspector import inspect_nginx_dump


ROOT = "/etc/nginx/nginx.conf"
INCLUDE = "/etc/nginx/server-manager/stream.conf"


def _dump(stream_body=None, extra_files=""):
    if stream_body is None:
        stream_body = f"    include {INCLUDE};\n"
    return (
        f"# configuration file {ROOT}:\n"
        "worker_processes auto;\n"
        "events { worker_connections 1024; }\n"
        "stream {\n"
        f"{stream_body}"
        "}\n"
        + (f"# configuration file {INCLUDE}:\n# included stream fragment\n"
           if INCLUDE in stream_body else "")
        + f"{extra_files}"
    )


class TestNginxDumpInspector(unittest.TestCase):
    def test_exact_include_directly_inside_single_top_level_stream(self):
        result = inspect_nginx_dump(_dump(), INCLUDE)
        self.assertTrue(result.valid, result.diagnostics)
        self.assertEqual(result.stream_block_count, 1)
        self.assertEqual(len(result.matching_includes), 1)
        item = result.matching_includes[0]
        self.assertEqual(item.context, ("stream",))
        self.assertEqual(item.source_file, ROOT)
        self.assertGreater(item.line, 0)

    def test_http_context_include_is_rejected(self):
        dump = (
            f"# configuration file {ROOT}:\n"
            "events {}\n"
            "http {\n"
            f"  include {INCLUDE};\n"
            "}\n"
            "stream {}\n"
        )
        result = inspect_nginx_dump(dump, INCLUDE)
        self.assertFalse(result.valid)
        self.assertTrue(any("top-level stream context" in x for x in result.diagnostics))

    def test_missing_include_is_rejected(self):
        result = inspect_nginx_dump(_dump("    # no managed include here\n"), INCLUDE)
        self.assertFalse(result.valid)
        self.assertTrue(any("found 0" in x for x in result.diagnostics))

    def test_duplicate_include_is_rejected(self):
        body = f"include {INCLUDE};\ninclude {INCLUDE};\n"
        result = inspect_nginx_dump(_dump(body), INCLUDE)
        self.assertFalse(result.valid)
        self.assertTrue(any("found 2" in x for x in result.diagnostics))

    def test_multiple_top_level_stream_blocks_are_rejected(self):
        result = inspect_nginx_dump(_dump() + "stream {}\n", INCLUDE)
        self.assertFalse(result.valid)
        self.assertEqual(result.stream_block_count, 2)

    def test_include_nested_in_server_is_not_accepted_as_stream_root_include(self):
        body = f"server {{ include {INCLUDE}; }}\n"
        result = inspect_nginx_dump(_dump(body), INCLUDE)
        self.assertFalse(result.valid)
        self.assertTrue(any("top-level stream context" in x for x in result.diagnostics))

    def test_comments_do_not_count_as_includes_or_blocks(self):
        body = f"    # include {INCLUDE}; stream {{ }}\n"
        result = inspect_nginx_dump(_dump(body), INCLUDE)
        self.assertFalse(result.valid)
        self.assertEqual(result.stream_block_count, 1)
        self.assertEqual(len(result.includes), 0)

    def test_braces_and_semicolons_inside_quotes_are_not_syntax(self):
        body = (
            'map $ssl_preread_server_name $backend {\n'
            '  default "text; with } brace";\n'
            '}\n'
            f'include "{INCLUDE}";\n'
        )
        # Braces and semicolons inside quoted map values are not structural;
        # the exact include remains directly in the stream context.
        result = inspect_nginx_dump(_dump(body), INCLUDE)
        self.assertTrue(result.valid, result.diagnostics)

    def test_globbed_include_does_not_match_exact_target(self):
        result = inspect_nginx_dump(_dump("include /etc/nginx/server-manager/*.conf;\n"), INCLUDE)
        self.assertFalse(result.valid)
        self.assertEqual(len(result.matching_includes), 0)

    def test_include_without_declaring_file_marker_is_rejected(self):
        dump = (
            "events {}\nstream {\n"
            + f"include {INCLUDE};\n"
            + "}\n"
            + f"# configuration file {INCLUDE}:\n# fragment\n"
        )
        result = inspect_nginx_dump(dump, INCLUDE)
        self.assertFalse(result.valid)
        self.assertTrue(any("no nginx -T configuration file source marker" in x for x in result.diagnostics))

    def test_include_target_must_appear_as_an_nginx_t_source_marker(self):
        dump = (
            f"# configuration file {ROOT}:\n"
            + "events {}\nstream {\n"
            + f"include {INCLUDE};\n"
            + "}\n"
        )
        result = inspect_nginx_dump(dump, INCLUDE)
        self.assertFalse(result.valid)
        self.assertTrue(any("source marker" in x for x in result.diagnostics))

    def test_duplicate_target_source_markers_are_rejected(self):
        dump = _dump() + f"# configuration file {INCLUDE}:\n# duplicate\n"
        result = inspect_nginx_dump(dump, INCLUDE)
        self.assertFalse(result.valid)
        self.assertTrue(any("source marker" in x for x in result.diagnostics))

    def test_unbalanced_braces_are_rejected(self):
        result = inspect_nginx_dump(_dump() + "http {\n", INCLUDE)
        self.assertFalse(result.valid)
        self.assertTrue(any("unclosed configuration blocks" in x for x in result.diagnostics))

    def test_unterminated_quote_is_rejected(self):
        result = inspect_nginx_dump(_dump('set $x "unterminated;\n'), INCLUDE)
        self.assertFalse(result.valid)
        self.assertTrue(any("unterminated quoted token" in x for x in result.diagnostics))

    def test_expected_path_must_be_absolute_and_literal(self):
        for path in ("relative.conf", "/etc/nginx/*.conf", "/etc/nginx/$name.conf"):
            with self.subTest(path=path):
                result = inspect_nginx_dump(_dump(), path)
                self.assertFalse(result.valid)

    def test_empty_dump_fails_closed(self):
        result = inspect_nginx_dump("", INCLUDE)
        self.assertFalse(result.valid)
        self.assertEqual(result.diagnostics, ("empty nginx dump",))


if __name__ == "__main__":
    unittest.main()
