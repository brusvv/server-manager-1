# Desired State exposure contract

**Status:** experimental POC contract. This defines IPv4 listener binding intent only; it is not a firewall policy and does not guarantee reachability or isolation.

## Values

| Exposure | Meaning | Eligible bind addresses |
|---|---|---|
| `public` | Bind to a public-facing IPv4 address observed by Inventory | `public_ipv4.addresses[]` |
| `private` | Bind to an RFC1918 IPv4 address configured on a local interface | `interfaces.interfaces[].addresses[]` where family is `inet` |
| `localhost` | Bind only to the loopback address | `127.0.0.1` |

The implementation is IPv4-only. IPv6 exposure semantics are not defined by this POC.

## IP selection compatibility

- `public`: `any_public`, `specific`, `same_as_service`, `separate_from_service`.
- `private`: `any_private`, `specific`, `same_as_service`, `separate_from_service`.
- `localhost`: `loopback`, `specific`, `same_as_service`.

A `specific` address must be an IPv4 address compatible with the service's exposure and must be present in the eligible Inventory address set before Planner emits a Plan IR.

`same_as_service` requires both services to have the same exposure. Planner resolves explicit same-IP relationships across candidate groups, not only inside one shared group.

`separate_from_service` is not valid for `localhost`: the POC defines one localhost bind address, so it cannot guarantee a distinct loopback IP. Public/private separation is resolved only from the address candidates available for that exposure.

## Fail-closed behavior

- Missing or unavailable interface Inventory does not mean there are no private interfaces; it means private exposure cannot be resolved and planning is unsatisfiable.
- An empty eligible address set never falls back to `0.0.0.0`.
- If a same-IP component contains conflicting specific addresses, planning is unsatisfiable.
- If a separate-IP constraint cannot be satisfied with available addresses, planning is unsatisfiable.
- Services with different exposure values cannot be combined into one shared ingress candidate.
- Plan IR carries the requested exposure and Plan Validator independently checks the emitted listener address against it.

## Important non-guarantees

- `private` is a bind-address choice, not a firewall guarantee. A host firewall, cloud security group, routing table, or upstream NAT can still expose a private service indirectly.
- `public` means an address is classified as public by the Inventory's public IPv4 source. It does not prove that the service is reachable from the Internet.
- `localhost` restricts the listener to IPv4 loopback `127.0.0.1`; IPv6 loopback `::1` is outside this schema.
- The POC does not configure firewall rules, routes, NAT, cloud security groups, or interface addresses.

## Plan IR compatibility

The service-level `exposure` field is now part of Plan IR schema `plan-ir-2`. Consumers must validate the schema version and must not interpret a `plan-ir-1` document as carrying exposure guarantees.
