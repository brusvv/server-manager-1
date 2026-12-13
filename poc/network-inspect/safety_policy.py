#!/usr/bin/env python3
"""
Safety Policy schema and fail-closed validation for network-inspect.

The policy is deliberately data-only. Rule evaluation remains in
planner.py, close to the specific facts each rule needs. This module
validates the complete policy envelope and rejects unknown or
unsupported actions before planning starts.
"""

from __future__ import annotations

import copy
from typing import Any


SCHEMA_VERSION = "safety-policy-1"

DEFAULT_SAFETY_POLICY = {
    "schema_version": SCHEMA_VERSION,
    "allow_remove": False,
    "rules": {
        "stop_on_unknown_owner": "stop",
        "unresolved_capability_not_assumed_available": "exclude_from_plan",
        "unsupported_capability_never_substituted": "exclude_from_plan",
        "migration_unsafe_requires_explicit_optin": "exclude_from_plan",
        "obfuscation_blocks_quic_sni_shared": "exclude_from_plan",
        "unmanaged_ingress_never_mutated": "exclude_from_plan",
        "firewall_authority_unknown_no_mutation": "exclude_from_plan",
    },
}

# Only these two rules currently have an explicit operator opt-out path.
# The other five encode mandatory safety invariants and cannot be
# weakened by a caller-supplied policy.
RULE_ACTIONS = {
    "stop_on_unknown_owner": ("stop", "allow"),
    "unresolved_capability_not_assumed_available": ("exclude_from_plan",),
    "unsupported_capability_never_substituted": ("exclude_from_plan",),
    "migration_unsafe_requires_explicit_optin": ("exclude_from_plan",),
    "obfuscation_blocks_quic_sni_shared": ("exclude_from_plan",),
    "unmanaged_ingress_never_mutated": ("exclude_from_plan",),
    "firewall_authority_unknown_no_mutation": ("exclude_from_plan", "allow"),
}

_TOP_LEVEL_KEYS = {"schema_version", "allow_remove", "rules"}


def validate(policy: Any) -> list[str]:
    """Return deterministic validation errors; an empty list means valid."""
    errors: list[str] = []
    if not isinstance(policy, dict):
        return ["policy must be an object/mapping"]

    unknown_top = sorted(set(policy) - _TOP_LEVEL_KEYS)
    missing_top = sorted(_TOP_LEVEL_KEYS - set(policy))
    if unknown_top:
        errors.append(f"unknown top-level field(s): {unknown_top!r}")
    if missing_top:
        errors.append(f"missing top-level field(s): {missing_top!r}")

    version = policy.get("schema_version")
    if version != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION!r} (got {version!r})")

    allow_remove = policy.get("allow_remove")
    if not isinstance(allow_remove, bool):
        errors.append("allow_remove must be a boolean")
    elif allow_remove is not False:
        errors.append("allow_remove must remain false until a separately reviewed removal workflow exists")

    rules = policy.get("rules")
    if not isinstance(rules, dict):
        errors.append("rules must be an object/mapping")
        return errors

    unknown_rules = sorted(set(rules) - set(RULE_ACTIONS))
    missing_rules = sorted(set(RULE_ACTIONS) - set(rules))
    if unknown_rules:
        errors.append(f"unknown rule id(s): {unknown_rules!r}")
    if missing_rules:
        errors.append(f"missing required rule id(s): {missing_rules!r}")

    for rule_id in sorted(RULE_ACTIONS):
        if rule_id not in rules:
            continue
        action = rules[rule_id]
        allowed = RULE_ACTIONS[rule_id]
        if not isinstance(action, str) or action not in allowed:
            errors.append(
                f"rules.{rule_id} must be one of {allowed!r} (got {action!r})"
            )

    return errors


def effective_policy(policy: Any = None) -> tuple[dict | None, list[str]]:
    """Return a detached, validated policy; invalid input never falls back."""
    candidate = copy.deepcopy(DEFAULT_SAFETY_POLICY if policy is None else policy)
    errors = validate(candidate)
    if errors:
        return None, errors
    return candidate, []
