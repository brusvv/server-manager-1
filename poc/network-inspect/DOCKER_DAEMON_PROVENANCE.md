# Docker daemon provenance boundary

**Status:** architecture gate for the experimental, read-only NGINX runtime POC. This document does not add a daemon detector and does not authorize host/container filesystem comparison.

## Why this is a separate proof obligation

The current Docker adapter invokes the Docker CLI and validates:

- the exact full container ID;
- running state, start time, and restart count before and after collection;
- stable container mount metadata;
- stable container-side filesystem metadata around `nginx -T`.

Those checks establish consistency of observations returned through the selected Docker CLI connection. They do **not** establish where the Docker Engine serving those requests is running.

That distinction matters before comparing host-side and container-side `device`/`inode` observations. A container filesystem belongs to the filesystem namespace/storage presented by the selected Engine. The machine running the Docker CLI may be a different machine.

## Endpoint evidence is not host attestation

Docker CLI connection selection can be affected by the active context and environment/configuration overrides. A future collector would need to capture the effective selection used by the exact commands, not merely inspect a default context or read one environment variable.

Even after resolving the effective endpoint, endpoint syntax alone is insufficient to attest the Engine host:

| Observed endpoint | What it supports | What it does not prove |
|---|---|---|
| `unix:///...` | The CLI is configured to connect through a Unix-domain socket path in its execution environment. | That the socket terminates at a local Docker Engine. A socket proxy or forwarding layer may lead elsewhere. |
| `ssh://...` | The CLI connection is routed through SSH to a remote endpoint. | Any local-host relationship between the CLI process and Engine. |
| `tcp://...` | The CLI connects to a TCP endpoint. | Whether the endpoint is local, remote, proxied, or forwarded without independently validated endpoint/host identity. |
| Missing, malformed, conflicting, or uncollected selection evidence | The effective endpoint is not established. | Any locality claim. |

A context name such as `default`, a socket pathname such as `/var/run/docker.sock`, or a successful `docker info` response is not, by itself, cryptographic or process-level proof of Engine locality.

## Current safety decision

**Do not compare host-side and container-side inode/device values.**

The current adapter remains valid for its narrower claim: it gathers stable, read-only evidence from the container selected by the Docker CLI. It must not upgrade that claim to “the container path is on this host” or “the host-side file is the same object.”

No endpoint heuristic should change `SAFE_TO_CONSIDER` into a host/container identity claim. In particular:

- `unix://` must not be treated as sufficient locality proof;
- `ssh://` and non-local/unknown `tcp://` endpoints must not be treated as local;
- missing or contradictory endpoint evidence must fail closed for any future cross-domain comparison;
- a caller-supplied boolean such as `is_local=true` is not acceptable evidence.

## What would be sufficient for a future cross-domain comparison

Choose and implement one explicit trust model before adding host/container identity checks:

1. **Trusted host-side collector:** run the host collector on the actual Docker Engine host under a defined deployment/trust boundary. Bind its response to the same Engine/container identity and collection window using an authenticated channel and a nonce or equivalent freshness mechanism.
2. **Engine-host attestation:** obtain a verifiable identity from the Engine host through a mechanism whose trust anchor is defined independently of the Docker CLI endpoint string. Document how proxies/forwarders are excluded or authenticated.
3. **No cross-domain comparison:** retain container-side evidence and host-side evidence as separate observations without claiming they refer to the same filesystem object. This is the safe default if no trusted host identity mechanism is available.

A future implementation must specify the trust anchor, identity binding, freshness/replay protection, proxy behavior, failure semantics, and tests for remote/proxied endpoints before it can enable cross-domain comparisons.

## Required tests before enabling the gate

At minimum, test:

- explicit remote SSH endpoint;
- TCP endpoint on loopback and non-loopback addresses (neither should be promoted to attested locality based only on text);
- Unix socket endpoint with and without a proxy/forwarding attestation (socket syntax alone remains insufficient);
- context selection overridden by environment/configuration;
- conflicting or unavailable context/endpoint observations;
- endpoint selection changing during a collection window;
- stale or replayed host-agent evidence;
- mismatched host identity, Engine identity, container ID, or collection nonce.

Until these conditions are met, the adapter's existing container-only `SAFE_TO_CONSIDER` status remains narrowly scoped and is not authorization for writes, reloads, or host/container inode equivalence.
