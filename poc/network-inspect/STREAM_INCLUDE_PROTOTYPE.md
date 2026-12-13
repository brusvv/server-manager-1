# NGINX stream-context include prototype

**Status:** renderer-only prototype. This is not an executable deployment target and is not connected to the installer, Compose, host files, or a live NGINX process.

## Separate artifact contracts

The existing `render(plan)` API remains unchanged:

- `target_kind = nginx_stream`
- `target_name = stream`
- content contains one complete top-level `stream { ... }` block.

The new `render_stream_include(plan)` API returns a different artifact:

- `artifact_id = nginx:stream-include`
- `target_kind = nginx_stream_include`
- `target_name = stream-include`
- content contains only the directives that belong inside an already-existing `stream {}` context. It has no outer `stream { }` wrapper.

Both APIs run through the same existing validation and deterministic group aggregation. The include API derives its body from the already-rendered full artifact; it does not duplicate SNI, listener, upstream, or PROXY-protocol rendering logic.

## Deliberate fail-closed boundary

The current `NginxExecutor` continues to support only `nginx_stream`. It rejects `nginx_stream_include` as `unsupported_artifact_kind`. This is intentional: an include artifact must not accidentally pass the current whole-stream target/preflight path, which does not establish an active include anchor, host/container path mapping, include context, or complete effective configuration.

No target mapping is defined for the new artifact. No path is inferred or hard-coded. No `nginx -T`, `nginx -t`, filesystem operation, Docker command, write, backup, reload, or rollback is performed.

## What remains before this can become executable

A later stage must define and test, separately:

1. An explicit deployment adapter with both host-side managed path and NGINX-runtime path.
2. Proof from the active `nginx -T` output that the exact include is loaded exactly once from inside exactly one top-level `stream {}` context.
3. Rejection of HTTP-context includes, `conf.d/default.conf` topologies, missing/duplicate/ambiguous include registrations, unknown path mappings, symlinks, and unowned targets.
4. Collision checks against the complete active configuration: listen endpoints, map variables, and upstream names.
5. Syntax validation of the complete effective configuration with the candidate include in place, without writing the live target.
6. Only after those checks, a separately reviewed transactional apply design.

The Panel's generated main `nginx.conf` remains Panel-owned. The POC must not add an include anchor or Compose mount as part of this renderer-only prototype.
