# Docker-backed NGINX runtime evidence adapter

**Status:** read-only adapter for the experimental POC. It is not connected to the installer, CLI, Compose, or any production execution path.

## What it runs

For one explicitly supplied, full 64-character Docker container ID, the adapter issues exactly three commands, in order:

1. \`docker inspect --type container --format '{{json .}}' FULL_ID\`
2. \`docker exec FULL_ID nginx -T\`
3. The same \`docker inspect\` again.

Commands are passed as argument arrays; no shell is invoked. The adapter does not accept a mutable container name or short ID. It requires the container to be running and checks the same full ID, \`StartedAt\`, \`RestartCount\`, and mount list before and after \`nginx -T\`. Any failure or lifecycle/mount change blocks the result.

The captured Docker mount list and \`nginx -T\` output are then passed to the pure runtime preflight from [NGINX_RUNTIME_PREFLIGHT.md](./NGINX_RUNTIME_PREFLIGHT.md).

## Safety boundary

- Only Docker inspect and \`docker exec ... nginx -T\` are issued.
- No shell, Docker socket API, file writes, container lifecycle operations, config changes, reloads, backups, or rollback.
- Tests use an injected fake command runner; CI never contacts Docker.
- Command timeout is 20 seconds, delegated to the existing shared \`run_command.run()\` primitive.
- Any command execution failure, invalid JSON, non-running container, invalid ID, missing mount list, or before/after lifecycle difference returns \`BLOCKED\`.

## Limitations

This narrows but does not eliminate time-of-check/time-of-use risk. It cannot prove the Docker daemon is trusted, that the CLI context points at the intended host, that the NGINX master serving traffic is the same process, or that the output is untruncated. It does not inspect filesystem objects, symlinks, permissions, mount shadowing, NGINX listen/map/upstream collisions, or complete NGINX grammar. It does not prove that the include is safe to modify.

A \`SAFE_TO_CONSIDER\` result is still only a read-only evidence result, not apply authorization.
