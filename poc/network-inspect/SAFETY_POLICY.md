# Safety Policy contract

**Status:** experimental POC contract. This policy is validated before Planner makes any decision. It does not authorize applying changes to a host.

## Document shape

A complete policy uses schema `safety-policy-1` and contains exactly these top-level fields:

- `schema_version`
- `allow_remove`
- `rules`

All seven rule IDs are required. Unknown fields, unknown rule IDs, missing rules, unsupported actions, and incorrect value types invalidate the whole policy. Invalid input stops planning; it never falls back to defaults.

When the caller omits the policy (`None`), Planner uses a detached copy of `DEFAULT_SAFETY_POLICY`. An explicitly supplied empty object is invalid.

## Rules

| Rule | Default | Permitted action | Enforcement |
|---|---|---|---|
| `stop_on_unknown_owner` | `stop` | `stop`, `allow` | Pre-generation stop when a specific requested listener has unresolved ownership |
| `unresolved_capability_not_assumed_available` | `exclude_from_plan` | Fixed | Capability eligibility rejects unresolved dimensions |
| `unsupported_capability_never_substituted` | `exclude_from_plan` | Fixed | Capability eligibility rejects unsupported dimensions |
| `migration_unsafe_requires_explicit_optin` | `exclude_from_plan` | Fixed | Shared QUIC candidate requires explicit migration tolerance |
| `obfuscation_blocks_quic_sni_shared` | `exclude_from_plan` | Fixed | Shared QUIC candidate requires the supported obfuscation state |
| `unmanaged_ingress_never_mutated` | `exclude_from_plan` | Fixed | Candidate is rejected if it would replace an existing listener whose compatibility/ownership cannot be established |
| `firewall_authority_unknown_no_mutation` | `exclude_from_plan` | `exclude_from_plan`, `allow` | New-port candidate is rejected when no authoritative firewall frontend is detected |

The two `allow` actions are explicit opt-outs. If used, the resulting Plan IR contains a warning naming the disabled guard. The other five rules are mandatory invariants in this schema and cannot be disabled by policy input.

## Removal

`allow_remove` must be the boolean `false`. Removal planning is not implemented as a supported workflow. Enabling it is rejected rather than silently accepted.

## Conservative ingress replacement rule

Inventory can identify a process or service owner, but that does not prove that the process/configuration is owned by this configurator or safe to replace. Until managed-resource identity and configuration composition are modeled, a candidate that would classify an existing listener as `change` is excluded.

This may reject a replacement that an operator knows is safe. That is intentional: the POC currently has no explicit, verifiable ownership/override contract for such a replacement.

## Boundaries and remaining work

- The policy schema is not a general-purpose condition DSL.
- Rule evaluation remains in Planner next to the relevant Inventory/Capability/Desired State facts.
- This policy does not define Desired State `exposure` semantics.
- It does not establish NGINX file ownership/composition, durable execution, rollback recovery, or a production runtime adapter.
- It does not make the POC part of installer flows or permit live configuration changes.
