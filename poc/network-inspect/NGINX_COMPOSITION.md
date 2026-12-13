# NGINX composition and ownership audit

**Status:** read-only architecture audit for the experimental `network-inspect` POC. No runtime mutation or installer integration is authorized by this document.

## Executive finding

The current NGINX Renderer produces one complete top-level `stream {}` fragment. The Executor can validate its metadata, resolve an operator-supplied target, inspect the target, count existing `stream {}` blocks, and ask an injected adapter to syntax-check the candidate fragment.

That is not yet a safe composition or apply path.

The candidate fragment is not the active complete NGINX configuration. The production repository has multiple deployment shapes, a panel-owned generated configuration, and a second writer from the Hysteria2 domain. The current `management_scope=managed` assertion is not evidence of exclusive ownership or safe replacement.

**Conclusion: do not connect this POC to installer flows or implement file replacement/reload yet.** The next implementation should be a dedicated, explicitly mounted NGINX stream include owned by server-manager, not an in-place rewrite of the panel's full `nginx.conf`.

## Evidence from the current repository

### 1. Renderer artifact scope

- `poc/network-inspect/renderers/nginx.py` emits at most one artifact:
  - `artifact_id = nginx:stream`
  - `target_kind = nginx_stream`
  - `target_name = stream`
  - content includes a top-level `stream { ... }` wrapper.
- Multi-group aggregation is already handled inside that artifact. It combines each group's map/upstream/server directives into the same `stream {}` context.
- The Renderer is pure and does not read the active configuration or filesystem.

### 2. Executor preflight is not composition

- `poc/network-inspect/executors/nginx.py` rejects multiple stream artifacts and checks target identity and explicit `management_scope`.
- Runtime preflight checks target stat information, obtains current config text, counts top-level `stream {}` openings, and syntax-checks the candidate artifact content.
- It does not merge the fragment into the active config before syntax validation.
- It does not verify that the resolved physical file is the active main config, that the stream block is in that file rather than an included file, or that a dedicated include is loaded inside the stream context.
- The command port is an interface only; there is no real implementation, write, backup, reload, or rollback.

Therefore a successful syntax check of the fragment alone is not proof that the final active configuration will be valid.

### 3. Physical configuration differs by deployment topology

Repository evidence:

- `lib/panel/nginx/variant_f.sh:159` writes a full `/opt/remnawave/nginx.conf`; its `stream {}` begins around line 318.
- `lib/panel/nginx/variant_j.sh:107` also writes a full `/opt/remnawave/nginx.conf`; its `stream {}` begins around line 281.
- `lib/panel/compose/colocated.sh` mounts that generated file as:
  - `/etc/nginx/conf.d/default.conf` when the selected topology does not require NGINX stream;
  - `/etc/nginx/nginx.conf` when `core_topology_requires_nginx_stream(MODE)` is true (F/J).
- `lib/panel/compose/remote.sh` (MODE=2) mounts the generated file as `/etc/nginx/conf.d/default.conf`.
- A `stream {}` directive is top-level only. A `conf.d/default.conf` file included from inside `http {}` cannot host a top-level stream context.

A single generic default target path is therefore unsafe. The current explicit TargetRegistry avoids guessing a path, but it does not yet prove the selected path is the active stream-capable configuration target.

### 4. Configuration ownership is shared

- `lib/panel/nginx/config.sh`, `variant_f.sh`, and `variant_j.sh` generate the panel's NGINX configuration.
- `lib/hy2/menu.sh:326-338` can insert a `hy-merger` HTTP location into `/opt/remnawave/nginx.conf` using `sed -i`.
- `docs/LEGACY_AUDIT.md` records this as CFG-02: Hysteria2 mutates a file generated and owned by the Panel domain.
- Panel topology generators replace the whole file with a heredoc. Any independently inserted content can be lost on regeneration.

Consequently, a generic `MANAGED` assertion on `/opt/remnawave/nginx.conf` does not establish a single writer. Treating the file as owned by the POC would create a destructive multi-writer conflict.

## Recommended composition model

### Dedicated include inside the existing stream context

For deployments that already have a top-level `stream {}` context and explicitly opt into the extension:

1. The Panel's F/J NGINX generator owns the main `nginx.conf` and inserts one stable include anchor inside its `stream {}` block, for example:
   `include /etc/nginx/server-manager-stream.d/*.conf;`
2. The colocated Compose definition mounts a dedicated host directory read-only into the NGINX container at that exact path.
3. Server-manager owns only its dedicated include file, not the Panel's main `nginx.conf`.
4. The include file contains stream-context directives only — no outer `stream {}` wrapper.
5. The Renderer artifact kind and target identity explicitly represent a stream-context include, not a whole top-level stream block.
6. Runtime preflight verifies through the active NGINX configuration dump that the expected include path is loaded inside exactly one top-level stream context, and that the include resolves to the intended host-managed file.
7. If the deployment has no stream context, no matching include anchor, an ambiguous include chain, or an unmanaged target, planning/preflight stops. It must not synthesize or rewrite the Panel's main config.

This creates a single-writer boundary for the generated include while leaving the Panel's main file and Hysteria2's existing HTTP extension untouched.

### Scope exclusions

- MODE=1 and MODE=2 configurations mounted as `conf.d/default.conf` are not stream-capable under the current topology. The POC must reject NGINX stream composition there unless a separate, deliberately designed deployment topology is introduced.
- The POC must not add a second top-level `stream {}` block.
- The POC must not replace an existing listener or merge into an existing SNI map automatically. Existing listener ownership and route semantics require explicit modelling.
- The POC must not infer the host/container path mapping from a filename or from the existence of a Docker container.

## Required changes before any apply implementation

### Renderer and artifact contract

- Introduce a new artifact kind for a stream-context include (name to be finalized with the Plan IR / executor contract).
- Render only the directives that belong inside `stream {}`; do not emit a second wrapper.
- Preserve deterministic ordering and existing duplicate map/upstream checks.
- Keep the existing top-level stream artifact contract separate if another consumer genuinely needs it; do not silently change its meaning.

### Target and ownership contract

- Represent both the host-side managed include path and the path as seen by the NGINX runtime, or provide an equally explicit deployment adapter that resolves both.
- Require explicit ownership of the dedicated include file and explicit evidence that the main config includes it in the correct context.
- Do not interpret `management_scope=managed` as proof that the main Panel-owned config is exclusively writable.
- Reject symlinked targets and ambiguous/multiple mappings.

### Runtime preflight

- Inspect the active configuration using the actual NGINX runtime (host or container) and its real `-T` output.
- Parse the configuration-file markers from `nginx -T`; prove which source file owns the include and where it is included.
- Verify exactly one top-level stream context and exactly one expected include registration.
- Syntax-check the complete candidate configuration, not the include fragment in isolation.
- Detect conflicts with existing listen endpoints, map variables, and upstream identifiers before any write.
- If the active config cannot be reconstructed unambiguously, stop.

### Future transactional apply (not part of this audit)

Only after the above gates pass:

1. Create a backup of the dedicated include file and record its hash/metadata.
2. Write a temporary candidate in the same filesystem and preserve required ownership/mode.
3. Validate the complete active NGINX config against the candidate using the actual runtime.
4. Atomically replace only the dedicated include file.
5. Reload NGINX and verify process health plus the expected listener state.
6. On any failure, restore the previous include atomically, revalidate, reload, and report rollback outcome.
7. Keep a durable transaction journal and lock against concurrent writers.

No step in this future list is implemented by this POC today.

## Acceptance criteria

The composition stage is not complete until tests prove:

- a stream-context include is accepted only when the expected include anchor exists in the active stream context;
- an HTTP-context include is rejected;
- a conf.d-only MODE=2 target is rejected;
- missing, duplicated, or ambiguous include paths are rejected;
- a stream block located in a different included file is not mistaken for the resolved target;
- multiple top-level stream blocks are rejected;
- duplicate listen endpoints, map variables, and upstream identifiers against the existing config are rejected;
- symlinks, wrong file types, and unknown ownership fail closed;
- candidate syntax is checked against the complete effective configuration;
- no main Panel-owned config file is rewritten by the POC;
- no write/reload occurs before every preflight gate passes.

## Decision

**Recommended:** adopt the dedicated stream-context include model for the F/J deployment only, with an explicit Panel-owned include anchor and a separate server-manager-owned include file.

Do not implement full-file composition or automatic modification of `/opt/remnawave/nginx.conf`. The current repository evidence shows that file is generated by Panel and modified by Hysteria2; it is not a safe single-writer target.
