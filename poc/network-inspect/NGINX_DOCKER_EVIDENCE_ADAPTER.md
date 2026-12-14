# Docker-backed NGINX runtime evidence adapter

**Status:** read-only adapter for the experimental POC. It is not connected to the installer, CLI, Compose, or any production execution path.

## Collection sequence

For one explicitly supplied, full 64-character Docker container ID, the adapter:

1. Runs Docker inspect and validates the running container identity, start time, restart count, and mount list.
2. Collects the exact runtime include path inside the container using the GNU-stat collector.
3. Runs `docker exec FULL_ID nginx -T`.
4. Collects the same runtime include path again.
5. Repeats Docker inspect and compares container identity, lifecycle, and mount metadata.
6. Requires the before/after filesystem inspections to be identical and passes the validated filesystem evidence, mount data, and `nginx -T` output to Runtime Preflight.

Each GNU-stat collection probes `stat --version` and performs two identical component walks. The adapter therefore gathers four component walks around `nginx -T`. It fails closed if GNU coreutils stat is absent, any component is a symlink/non-directory parent, metadata changes, or any Docker/NGINX command fails.

## Command safety

Commands are passed as argument arrays; no shell is invoked. The adapter does not accept a mutable container name or short ID. It uses only:

- `docker inspect --type container --format '{{json .}}' FULL_ID`
- `docker exec FULL_ID stat --version`
- `docker exec FULL_ID stat -c '%f %u %g %d %i' -- PATH_COMPONENT`
- `docker exec FULL_ID nginx -T`

No shell, Docker socket API, file writes, container lifecycle operations, config changes, reloads, backups, or rollback occur. Tests use an injected fake command runner; CI never contacts Docker. Each command has a 20-second timeout.

## Limitations

This narrows but does not eliminate time-of-check/time-of-use risk. Docker exec does not provide descriptor-relative traversal. The adapter cannot prove the Docker daemon is trusted, that the CLI context points at the local host, that the NGINX master serving traffic is the same process, or that output is untruncated.

It checks container-side filesystem evidence only. It does not compare host/container inode values because Docker daemon locality is not established; a remote Docker context would make local-host inode comparison invalid. Host-side evidence and daemon provenance are future gates.

A `SAFE_TO_CONSIDER` result is still only a read-only evidence result, not apply authorization.
