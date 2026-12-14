# NGINX container filesystem evidence collector

**Status:** read-only, standalone Docker collector. Not yet integrated into the Docker runtime preflight.

## Contract

`collect_container_path_evidence(container_id, path, ...)`:

1. Requires a full lowercase 64-character container ID; names and short IDs are rejected.
2. Probes `stat --version` and accepts only a GNU coreutils `stat` identity. No coreutils version is pinned.
3. Inspects each absolute path component separately using:
   `docker exec FULL_ID stat -c '%f %u %g %d %i' -- PATH_COMPONENT`.
4. Stops immediately if a component is a symlink or a non-directory parent. It does not issue a descendant lookup after observing either condition.
5. Repeats the complete component walk and requires identical metadata.
6. Passes the evidence to the same pure `inspect_path_evidence` policy used by the host collector.

No shell is invoked. Every command is an argument array and has a 20-second timeout. The collector reads metadata only; it does not read file contents or change the container.

GNU coreutils documents `%f` as raw mode, `%u`/`%g` as owner IDs, `%d` as `st_dev`, and `%i` as inode. GNU `stat` does not dereference a symbolic-link operand unless `-L` is specified. References: https://www.gnu.org/software/coreutils/manual/html_node/stat-invocation.html and https://manpages.debian.org/unstable/coreutils/stat.1.en.html.

## Fail-closed behavior

- Missing `stat`, non-GNU implementation, malformed output, command errors, missing path components, symlinks, non-directory parents, policy violations, or metadata changes all block collection.
- The collector does not fall back to BusyBox, Python, `find`, `readlink`, or shell scripts.
- A GNU coreutils version is detected, not pinned.

## Limitations

- Two matching walks narrow but do not eliminate path replacement races; Docker exec does not provide descriptor-relative traversal.
- This module does not independently inspect Docker container lifecycle or mounts. The existing Docker runtime adapter's inspect-before/after window must be integrated in a later step.
- It does not prove that the Docker CLI talks to a local daemon. Therefore it does not compare container `device/inode` values with host-side inode values; remote Docker contexts would make that comparison invalid.
- It does not establish that the NGINX master serving traffic is the process observed by `nginx -T`.
- It does not change configuration, create files, install tools, modify containers, reload services, back up, or roll back.
- It is not apply authorization and is not connected to installer/Compose/CLI paths.
