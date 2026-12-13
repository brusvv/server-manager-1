#!/usr/bin/env python3
"""
tests/test_desired_state.py
==============================

Focused unit tests for desired_state.py's `backend_hint` validation —
added alongside the backend endpoint semantic path (see plan_ir.py's
`build_backend()` and planner.py's own backend_hint gate). Scoped
narrowly to backend_hint: the rest of desired_state.py's validation
surface (port/ip/tls/quic/proxy_protocol/exclusivity/cross-service
sharing) has no dedicated unit test file of its own yet and is out of
scope for this change.
"""

from __future__ import annotations

import unittest

import _loader  # noqa: F401 - adds poc/network-inspect/ to sys.path

import desired_state as ds


def _doc(backend_hint):
    return {
        "schema_version": ds.SCHEMA_VERSION,
        "services": [{
            "id": "xray",
            "transport": "tcp",
            "exposure": "public",
            "port": {"selection": "specific", "value": 443, "sharing": "allowed"},
            "ip": {"selection": "any_public", "value": None, "same_as_service": None, "separate_from_service": None},
            "backend_hint": backend_hint,
        }],
    }


class TestBackendHint(unittest.TestCase):
    def test_valid_loopback_port_is_accepted(self):
        result = ds.validate(_doc({"loopback_port": 8443}))
        self.assertTrue(result.valid, result.errors)

    def test_absent_backend_hint_is_accepted(self):
        doc = _doc({"loopback_port": 8443})
        del doc["services"][0]["backend_hint"]
        result = ds.validate(doc)
        self.assertTrue(result.valid, result.errors)

    def test_port_below_range_is_rejected(self):
        result = ds.validate(_doc({"loopback_port": 0}))
        self.assertFalse(result.valid)
        self.assertIn("invalid_port_value", [e.code for e in result.errors])

    def test_port_above_range_is_rejected(self):
        result = ds.validate(_doc({"loopback_port": 65536}))
        self.assertFalse(result.valid)
        self.assertIn("invalid_port_value", [e.code for e in result.errors])

    def test_non_integer_port_is_rejected(self):
        result = ds.validate(_doc({"loopback_port": "8443"}))
        self.assertFalse(result.valid)
        self.assertIn("invalid_port_value", [e.code for e in result.errors])

    def test_backend_hint_not_a_mapping_is_rejected(self):
        result = ds.validate(_doc(8443))
        self.assertFalse(result.valid)
        self.assertIn("invalid_type", [e.code for e in result.errors])

    def test_missing_loopback_port_is_rejected(self):
        result = ds.validate(_doc({}))
        self.assertFalse(result.valid)
        self.assertIn("missing_field", [e.code for e in result.errors])


class TestSniHostnameValidation(unittest.TestCase):
    def _document(self, values):
        doc = _doc({"loopback_port": 8443})
        doc["services"][0]["tls"] = {"mode": "passthrough", "sni_values": values}
        return doc

    def test_valid_dns_hostname_is_accepted(self):
        result = ds.validate(self._document(["xray.example.com", "xn--bcher-kva.example"]))
        self.assertTrue(result.valid, result.errors)

    def test_empty_sni_list_is_accepted_for_default_backend(self):
        result = ds.validate(self._document([]))
        self.assertTrue(result.valid, result.errors)

    def test_config_injection_characters_are_rejected(self):
        for value in ("bad.example; include /etc/passwd", "bad.example\\nstream {", "bad$host.example"):
            with self.subTest(value=value):
                result = ds.validate(self._document([value]))
                self.assertFalse(result.valid)
                self.assertIn("invalid_sni_hostname", [e.code for e in result.errors])

    def test_wildcard_and_ip_literal_are_rejected(self):
        for value in ("*.example.com", "127.0.0.1", "2001:db8::1"):
            with self.subTest(value=value):
                result = ds.validate(self._document([value]))
                self.assertFalse(result.valid)
                self.assertIn("invalid_sni_hostname", [e.code for e in result.errors])

    def test_empty_label_and_overlong_label_are_rejected(self):
        for value in ("a..example.com", ("a" * 64) + ".example.com"):
            with self.subTest(value=value):
                result = ds.validate(self._document([value]))
                self.assertFalse(result.valid)
                self.assertIn("invalid_sni_hostname", [e.code for e in result.errors])



class TestExposureIpContract(unittest.TestCase):
    def _document(self, exposure, selection, value=None, same_as=None, separate_from=None):
        service = {
            "id": "svc", "transport": "tcp", "exposure": exposure,
            "port": {"selection": "specific", "value": 443, "sharing": "allowed"},
            "ip": {"selection": selection, "value": value,
                   "same_as_service": same_as, "separate_from_service": separate_from},
        }
        return {"schema_version": ds.SCHEMA_VERSION, "services": [service]}

    def test_public_any_public_is_valid(self):
        self.assertTrue(ds.validate(self._document("public", "any_public")).valid)

    def test_private_any_private_is_valid(self):
        self.assertTrue(ds.validate(self._document("private", "any_private")).valid)

    def test_localhost_loopback_is_valid(self):
        self.assertTrue(ds.validate(self._document("localhost", "loopback")).valid)

    def test_exposure_selection_mismatch_is_rejected(self):
        for exposure, selection in (("public", "any_private"), ("private", "any_public"),
                                    ("localhost", "any_public"), ("localhost", "any_private")):
            with self.subTest(exposure=exposure, selection=selection):
                result = ds.validate(self._document(exposure, selection))
                self.assertFalse(result.valid)
                self.assertIn("ip_selection_exposure_mismatch", [e.code for e in result.errors])

    def test_specific_private_address_matches_private_exposure(self):
        result = ds.validate(self._document("private", "specific", "192.168.10.5"))
        self.assertTrue(result.valid, result.errors)

    def test_specific_public_documentation_address_is_accepted_for_fixtures(self):
        result = ds.validate(self._document("public", "specific", "203.0.113.10"))
        self.assertTrue(result.valid, result.errors)

    def test_specific_address_with_wrong_exposure_is_rejected(self):
        result = ds.validate(self._document("private", "specific", "8.8.8.8"))
        self.assertFalse(result.valid)
        self.assertIn("ip_exposure_mismatch", [e.code for e in result.errors])

    def test_cgnat_address_is_not_public_exposure(self):
        result = ds.validate(self._document("public", "specific", "100.64.0.10"))
        self.assertFalse(result.valid)
        self.assertIn("ip_exposure_mismatch", [e.code for e in result.errors])

    def test_localhost_specific_must_be_loopback_bind(self):
        result = ds.validate(self._document("localhost", "specific", "192.168.1.10"))
        self.assertFalse(result.valid)
        self.assertIn("ip_exposure_mismatch", [e.code for e in result.errors])

    def test_localhost_cannot_request_separate_ip(self):
        doc = self._document("localhost", "separate_from_service", separate_from="other")
        doc["services"].append({
            "id": "other", "transport": "tcp", "exposure": "localhost",
            "port": {"selection": "specific", "value": 8443, "sharing": "allowed"},
            "ip": {"selection": "loopback", "value": None,
                   "same_as_service": None, "separate_from_service": None},
        })
        result = ds.validate(doc)
        self.assertFalse(result.valid)
        self.assertIn("localhost_cannot_separate_ip", [e.code for e in result.errors])

    def test_same_as_service_requires_same_exposure(self):
        doc = self._document("private", "same_as_service", same_as="other")
        doc["services"].append({
            "id": "other", "transport": "tcp", "exposure": "public",
            "port": {"selection": "specific", "value": 8443, "sharing": "allowed"},
            "ip": {"selection": "any_public", "value": None,
                   "same_as_service": None, "separate_from_service": None},
        })
        result = ds.validate(doc)
        self.assertFalse(result.valid)
        self.assertIn("same_as_exposure_mismatch", [e.code for e in result.errors])


if __name__ == "__main__":
    unittest.main()
