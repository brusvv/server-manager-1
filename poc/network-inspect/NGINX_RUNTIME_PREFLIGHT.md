# Read-only NGINX runtime preflight contract

**Status:** pure orchestration of caller-supplied runtime evidence. No Docker or NGINX command is executed, no filesystem is accessed, and no configuration is changed.

## Contract

`inspect_runtime_preflight(...)` combines the two preceding narrow validators:

1. Exact actual/expected container-ID equality.
2. Exact host include path to runtime include path mapping from supplied Docker inspect mount records.
3. Successful `nginx -T` command result (exit code zero and non-empty stdout).
4. Strict `nginx -T` topology inspection: exactly one top-level `stream {}`, one literal include directly inside it, and one target source marker.
5. The include directive must be declared by the exact expected root configuration file.

The function aggregates independent failures and returns either:

- `SAFE_TO_CONSIDER` — every check in this narrow contract passed.
- `BLOCKED` — one or more checks failed or required evidence was missing.

**SAFE_TO_CONSIDER is not apply authorization.** It does not mean the include is safe to write, that the active configuration is collision-free, or that reload/rollback will succeed.

## Evidence contract for a future adapter

A future adapter must obtain Docker inspect data and `nginx -T` output from the same intended, currently running container. It must pass the full container ID from that inspect operation as both the actual identity and the identity it intended to inspect. The orchestration function compares the IDs but cannot establish their provenance or freshness.

The `nginx -T` output must be captured without truncation. A zero exit code and non-empty stdout are necessary, but this pure layer cannot independently prove completeness.

## Explicit limitations

- No Docker Engine API/socket integration or command execution.
- No container lifecycle/freshness/provenance verification beyond comparing supplied ID strings.
- No filesystem existence, type, ownership, permissions, symlink, or parent-directory checks.
- No detection of mount overlays/shadowing beyond the existing exact mapping validator's ambiguity rules.
- No proof that the NGINX master process whose output was supplied is the process serving traffic.
- No full NGINX grammar validation; this is not a replacement for `nginx -t`.
- No scan for `listen`, `map`, or `upstream` name/port collisions.
- No TargetRegistry integration, Compose/installer changes, writes, backups, reloads, or rollback.

This is a read-only evidence aggregation contract, not a deployment adapter or an apply gate.


## Candidate collision gate

The preflight now requires a non-empty caller-supplied rendered stream-context candidate. After the existing container, bind-mount, and `nginx -T` topology checks pass, it runs the stream collision inspector against that candidate. The currently loaded managed include is excluded only by its exact runtime source-marker path, so a replacement is not compared against itself; declarations from all other parsed active sources remain eligible for collision checks. Any collision or parser diagnostic makes the result `BLOCKED`. The Docker evidence adapter forwards this candidate unchanged and remains read-only.

This does not expand arbitrary NGINX include graphs or prove full effective-config semantics. A passing result is still only `SAFE_TO_CONSIDER`, not apply authorization.
