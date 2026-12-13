#!/usr/bin/env python3
"""Tests for the strict, fail-closed Safety Policy schema."""

from __future__ import annotations

import copy
import unittest

import _loader  # noqa: F401
import safety_policy


class TestSafetyPolicySchema(unittest.TestCase):
    def test_default_policy_is_valid_and_detached(self):
        policy, errors = safety_policy.effective_policy()
        self.assertEqual(errors, [])
        self.assertEqual(policy, safety_policy.DEFAULT_SAFETY_POLICY)
        self.assertIsNot(policy, safety_policy.DEFAULT_SAFETY_POLICY)
        self.assertIsNot(policy["rules"], safety_policy.DEFAULT_SAFETY_POLICY["rules"])

    def test_complete_default_policy_is_valid(self):
        self.assertEqual(safety_policy.validate(copy.deepcopy(safety_policy.DEFAULT_SAFETY_POLICY)), [])

    def test_non_mapping_is_rejected(self):
        for value in ([], "policy", 1, True):
            with self.subTest(value=value):
                self.assertTrue(safety_policy.validate(value))

    def test_empty_mapping_does_not_fall_back_to_defaults(self):
        policy, errors = safety_policy.effective_policy({})
        self.assertIsNone(policy)
        self.assertTrue(errors)

    def test_missing_rule_is_rejected(self):
        policy = copy.deepcopy(safety_policy.DEFAULT_SAFETY_POLICY)
        del policy["rules"]["stop_on_unknown_owner"]
        self.assertTrue(any("missing required rule" in e for e in safety_policy.validate(policy)))

    def test_unknown_rule_is_rejected(self):
        policy = copy.deepcopy(safety_policy.DEFAULT_SAFETY_POLICY)
        policy["rules"]["stop_everything"] = "stop"
        self.assertTrue(any("unknown rule id" in e for e in safety_policy.validate(policy)))

    def test_unknown_top_level_field_is_rejected(self):
        policy = copy.deepcopy(safety_policy.DEFAULT_SAFETY_POLICY)
        policy["fallback"] = "allow"
        self.assertTrue(any("unknown top-level field" in e for e in safety_policy.validate(policy)))

    def test_unknown_action_is_rejected(self):
        policy = copy.deepcopy(safety_policy.DEFAULT_SAFETY_POLICY)
        policy["rules"]["stop_on_unknown_owner"] = "maybe"
        effective, errors = safety_policy.effective_policy(policy)
        self.assertIsNone(effective)
        self.assertTrue(any("stop_on_unknown_owner" in e for e in errors))

    def test_mandatory_safety_invariants_cannot_be_disabled(self):
        policy = copy.deepcopy(safety_policy.DEFAULT_SAFETY_POLICY)
        policy["rules"]["unmanaged_ingress_never_mutated"] = "allow"
        self.assertTrue(safety_policy.validate(policy))

    def test_removal_cannot_be_enabled(self):
        policy = copy.deepcopy(safety_policy.DEFAULT_SAFETY_POLICY)
        policy["allow_remove"] = True
        self.assertTrue(any("allow_remove must remain false" in e for e in safety_policy.validate(policy)))

    def test_removal_flag_requires_boolean_not_integer(self):
        policy = copy.deepcopy(safety_policy.DEFAULT_SAFETY_POLICY)
        policy["allow_remove"] = 0
        self.assertTrue(any("allow_remove must be a boolean" in e for e in safety_policy.validate(policy)))

    def test_explicit_opt_out_actions_are_valid(self):
        policy = copy.deepcopy(safety_policy.DEFAULT_SAFETY_POLICY)
        policy["rules"]["stop_on_unknown_owner"] = "allow"
        policy["rules"]["firewall_authority_unknown_no_mutation"] = "allow"
        self.assertEqual(safety_policy.validate(policy), [])


if __name__ == "__main__":
    unittest.main()
