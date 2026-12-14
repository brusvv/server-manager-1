# NGINX host-side evidence trust model

**Status:** architecture specification for the experimental read-only POC. This document does not implement a host agent, establish daemon locality, compare host/container inode values, or authorize configuration changes.

## 1. Existing building blocks

The POC already has two distinct collectors:

- `nginx_filesystem_collector.py` performs Linux/POSIX host-side descriptor-relative traversal. It opens each parent with `O_DIRECTORY | O_NOFOLLOW`, obtains directory metadata through open descriptors, and inspects the leaf without following symlinks.
- `nginx_docker_filesystem.py` collects container-side metadata using fixed Docker CLI argument arrays and GNU coreutils `stat`. It performs two matching component walks.

These collectors do not currently establish that their observations belong to the same physical host or the same bind-mounted object. Their outputs must remain separate evidence domains.

## 2. Security objective

Before any future host/container identity comparison, establish all of the following within one bounded collection transaction:

1. The host collector is executing on the machine that runs the Docker Engine serving the target container.
2. The Engine connection is direct and local, not an SSH/TCP context, remote daemon, socket proxy, or forwarding process.
3. The inspected container is the exact full container ID expected by the caller.
4. The host-side path is derived from the Engine's actual bind-mount metadata, not supplied independently by an untrusted caller.
5. The host and container observations refer to the same bind mount and were collected within one freshness window.
6. Evidence cannot be replayed for another container, path, Engine, or collection request.

A local-looking Docker CLI endpoint is not sufficient for any of these claims.

## 3. Initial supported trust profile

The first implementation should deliberately support only one narrow profile:

**Rootful Linux Docker Engine, directly listening on a local Unix-domain socket, with the collector running as root on that same Linux host.**

Initially unsupported and therefore `BLOCKED`:

- Docker CLI `ssh://` and `tcp://` endpoints;
- Docker contexts whose effective endpoint is not the explicitly configured local socket;
- Unix sockets whose peer cannot be tied to the Docker daemon process;
- socket proxies, forwarding daemons, API gateways, and unknown intermediaries;
- rootless Docker;
- Docker Desktop / VM-backed engines;
- Windows and non-Linux hosts;
- socket activation or alternate daemon arrangements until independently tested;
- remote host-agent transport (a separate future protocol).

This is a compatibility boundary, not a claim that the unsupported arrangements are inherently unsafe. They simply lack the required proof in this first profile.

## 4. Direct Engine peer verification

The host collector must not infer locality from Docker CLI context text. It should connect directly to one explicitly configured Unix socket and inspect the connected peer.

Proposed verification sequence:

1. Validate the socket path as an absolute normalized path.
2. Open the Unix-domain socket directly; do not invoke the Docker CLI for the provenance check.
3. Obtain Linux peer credentials with `SO_PEERCRED`.
4. Resolve the peer PID and capture stable process identity:
   - PID;
   - `/proc/<pid>/stat` start time;
   - effective UID/GID;
   - executable identity from `/proc/<pid>/exe`;
   - process command line and cgroup as supporting diagnostics.
5. Require the peer executable to match the supported Docker daemon executable identity and require the expected privileged execution profile.
6. Re-read process identity after the Engine request and reject PID reuse, process replacement, or identity drift.
7. Query the Engine API over that same socket connection and require the returned container ID to match the caller's full 64-character ID.
8. Keep the socket peer identity, Engine response, container identity, and collection nonce in one evidence record.

If `SO_PEERCRED` identifies a proxy, systemd intermediary, unexpected process, or cannot be read, return `BLOCKED`. Do not silently fall back to Docker CLI context information.

### Important limitations

- Peer credentials identify the process at the other end of the local socket connection; they do not prove that the host kernel or root account is uncompromised.
- Executable path and process metadata are supporting identity evidence, not cryptographic attestation against a malicious root user.
- A process name or command-line substring alone is never sufficient.
- If the supported Docker deployment uses socket activation or another legitimate intermediary, add it only after an explicit tested identity protocol exists. Do not weaken the initial profile with permissive heuristics.

## 5. Deriving host path from Engine mount evidence

The collector must obtain the target container's mount list through the same verified Engine socket and exact container ID.

For the managed runtime include:

1. Require exactly one relevant bind mount.
2. Validate its source and destination as normalized absolute paths.
3. Derive the host-side include path by applying the validated relative suffix from the runtime destination to the bind source.
4. Require the derived host path to equal the independently configured expected host path.
5. Reject ambiguous overlapping mounts, shadowing mounts, non-bind mounts, missing source/destination data, and malformed path relationships.
6. Collect host metadata from the derived path using the existing descriptor-relative no-follow collector.
7. Collect container metadata from the runtime path using a collector bound to the same Engine/container identity.

The caller must not be able to submit an arbitrary host path and have it treated as the source of truth.

## 6. Transaction envelope and freshness

Each collection request must carry a cryptographically random nonce generated by the orchestrator. The host collector must return the exact nonce unchanged, along with:

- protocol/schema version;
- collection ID;
- host identity label or enrolled host key ID;
- Engine peer PID and process start time;
- Engine identity fields returned by the direct API connection;
- full container ID;
- normalized host and runtime paths;
- selected mount source, destination, and mount type;
- host filesystem inspection;
- container filesystem inspection;
- monotonic start/end timestamps and wall-clock timestamp for diagnostics;
- collector version/build identity.

The response must be bound to the request and authenticated. For a future remote-agent design, use mutually authenticated transport and bind the nonce, host identity, Engine identity, container ID, and all evidence fields into the authenticated response. A caller-supplied `is_local` flag, unsigned JSON, or a nonce by itself is not authentication.

For an initial same-host in-process collector, the process boundary and local trust assumptions must be explicit. Do not describe plain stdout JSON as cryptographic attestation.

Reject:

- missing or mismatched nonce;
- stale request or response;
- duplicate/replayed collection ID;
- host or Engine identity changes;
- container ID mismatch;
- mount source/destination drift;
- host or container path mismatch;
- metadata changes during collection;
- incomplete or unsupported evidence.

## 7. Host identity and remote deployment

A machine hostname, IP address, Docker context name, or socket pathname is not a stable authenticated host identity.

If the product later needs to run the orchestrator on a management workstation and collect evidence from a remote Docker host, use a separately enrolled host agent:

- each host has a provisioned identity key;
- the orchestrator authenticates the agent and validates its certificate/key against enrollment;
- the agent performs the direct Engine peer check locally;
- the signed response binds the request nonce and complete evidence envelope;
- keys can be rotated and revoked;
- stale responses and host substitution are rejected.

Do not attempt to turn SSH endpoint parsing into host attestation. SSH transport can be part of a future authenticated agent channel, but the agent must still prove that its local Engine connection is the supported direct daemon connection.

## 8. Preflight status semantics

Until the complete trust profile is implemented and independently tested:

- keep host and container evidence separate;
- do not compare their `device` or `inode` fields;
- do not claim that a host path is the object mounted into the container;
- do not use host evidence to upgrade the current container-only result;
- do not change `SAFE_TO_CONSIDER` into apply authorization.

When a future provenance gate is introduced, missing, ambiguous, unsupported, stale, unauthenticated, or inconsistent evidence must produce `BLOCKED`.

## 9. Implementation sequence

Implement in separate reviewable steps:

1. **Pure evidence schema:** immutable typed records and strict validation for the transaction envelope. No process, socket, Docker, or filesystem calls.
2. **Linux Engine peer probe:** direct Unix socket connection, peer credentials, stable process identity, and explicit rootful-daemon allowlist. Unit tests with injected OS/socket adapters.
3. **Direct Engine API adapter:** query Engine and container metadata over the verified socket; no Docker CLI context inheritance.
4. **Mount-derived host path:** derive the exact host include path from the verified container mount record; reuse existing pure mount mapping validation.
5. **Host/container transaction orchestration:** bind host and container collection to one nonce, Engine identity, container ID, and mount record.
6. **Cross-domain comparison:** only after the above gates and adversarial tests pass; compare only the exact bind-mounted target and document filesystem semantics.
7. **Remote agent:** separate design and review; do not combine it with the first local rootful implementation.

Each stage must remain read-only. No installer, Compose, CLI menu, executor, backup, file write, reload, rollback, or production integration is in scope.

## 10. Required adversarial tests

- direct rootful dockerd Unix socket accepted under the documented supported profile;
- Unix socket connected to a proxy process rejected;
- unexpected peer executable rejected;
- peer PID reused or process start time changed during collection;
- daemon process replaced during collection;
- SSH/TCP Docker CLI endpoint cannot bypass the direct-socket requirement;
- socket activation and rootless profiles rejected until explicitly supported;
- Engine returns a different container ID;
- multiple or shadowing bind mounts rejected;
- mount source/destination changes during collection;
- host path derived from mount differs from configured expected path;
- symlink parent/leaf and path replacement attempts fail closed;
- nonce mismatch, replay, stale response, and host identity mismatch rejected;
- incomplete evidence cannot produce a successful provenance result.

## Decision

The existing host-side collector is a useful low-level primitive, but it is not a host identity or Docker daemon provenance mechanism. The next code change should begin with the pure evidence schema and strict validation only. Do not wire the existing host collector into Runtime Preflight until the Engine peer and evidence-binding stages exist.
