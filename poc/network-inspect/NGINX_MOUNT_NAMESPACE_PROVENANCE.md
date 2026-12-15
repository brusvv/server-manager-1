# Mount-namespace provenance for host-side container descriptors

**Status:** design/research decision record, stacked after PR #53. No collector behavior is changed by this document. The PR #53 same-namespace equality gate remains mandatory until the experiment below is implemented and passes.

## Problem

PR #53 binds ordinary `mnt_id` values read from the collector's `/proc/self/fdinfo/<fd>` to an Engine `/proc/<pid>/mountinfo` snapshot only after requiring exact equality of the collector and target-container mount-namespace identities.

That is safe but rejects the ordinary deployment shape where a host-side collector and a Docker container have distinct mount namespaces. It must not be fixed by dropping the equality check and comparing numbers from unrelated snapshots.

## Existing primitives

The repository already has the pieces for a possible namespace-local route:

- `ProcessRootHandle` retains a pidfd, a pinned `/proc/<pid>` directory FD, a mount-namespace FD/identity, and the target process root FD.
- `collect_container_path_from_root()` opens components beneath that pinned root using `openat2` and retains exact descriptors while reading metadata and mount IDs.
- `VerifiedEngineSession` is bound to one peer-verified local Engine connection, has a fixed read-only mountinfo operation, and re-inspects the container identity.
- `parse_mountinfo_text()` parses bounded Linux mountinfo records.
- `read_host_mountinfo_snapshot()` is specifically for the collector's own namespace; it is not a substitute for target-process mountinfo.

The pinned `proc_fd` is the key additional capability: a future collector can attempt to read the fixed `mountinfo` entry relative to that already-open procfs process directory, rather than reading `/proc/self/mountinfo`.

## Candidate design — not yet accepted

1. Keep the existing pidfd, process start-time, root-FD, namespace-FD, and same-session Engine inspect checks.
2. Acquire a bounded target-process mountinfo snapshot through the pinned `proc_fd` (fixed relative name `mountinfo`; no caller-supplied path). Sample the pinned namespace identity before and after the read.
3. Independently acquire the Engine exec mountinfo snapshot through the existing fixed operation on the same retained Engine session.
4. Require the target process namespace identity and Engine exec namespace identity to match exactly. Preserve the existing process/container revalidation around the complete transaction.
5. Parse both snapshots independently. Compare their namespace-local mount records under an explicitly defined equivalence contract; do not assume path strings are interchangeable if process roots differ.
6. Test whether the ordinary `mnt_id` obtained from each collector-owned descriptor opened through the pinned `/proc/<pid>/root` resolves in the target process's mountinfo snapshot. Do not compare it to collector `/proc/self/mountinfo` unless the descriptor is independently proven to belong to the collector namespace.
7. Keep `STATX_MNT_ID_UNIQUE` descriptor-local. Never compare it numerically with ordinary mount IDs or with another namespace's unique IDs.
8. If the descriptor ID cannot be resolved uniquely in the target snapshot, either snapshot is unstable, process/Engine identities drift, or the mount record cannot be correlated, return `INDETERMINATE` and block.

This is a candidate only. Linux documentation describes `mnt_id` as the ID of the mount containing the opened file and points to mountinfo for the corresponding mount record, but it does not, by itself, prove the exact cross-process behavior needed here: a collector-owned FD opened through another process's `/proc/<pid>/root` magic link, then correlated against that target process's mountinfo. That behavior must be demonstrated on supported kernels before the PR #53 gate is changed.

## Opt-in kernel experiment added

The branch now contains `tests/test_nginx_linux_mount_namespace_provenance.py`. It is deliberately excluded from ordinary CI execution and requires explicit opt-in on a disposable rootful Linux host with `CAP_SYS_ADMIN`; the optional process-root subprobe additionally uses `CAP_SYS_CHROOT`:

```sh
NETWORK_INSPECT_RUN_MOUNT_NS_INTEGRATION=1 python -m unittest discover \
  -s poc/network-inspect/tests -p 'test_nginx_linux_mount_namespace_provenance.py' -v
```

The test forks a child, creates a private mount namespace, bind-mounts a temporary directory, then adds two nested bind mounts beneath the first, at `target/nested` and `target/nested/deeper`. It pins the child with the existing pidfd/process-root handle and opens descriptors beneath `/proc/<pid>/root` using the existing `openat2` helper: the root descriptor, a file on the outer bind mount, a file on the first nested bind mount, and a file on the second nested bind mount. It reads each ordinary `fdinfo mnt_id` and requires all four IDs to resolve exactly once in the pinned target-process mountinfo to `/`, the outer bind mountpoint, `target/nested`, and `target/nested/deeper` respectively. It requires the three bind-mount IDs to be distinct. Two target mountinfo snapshots must agree for all four records; independently read collector mountinfo must not contain any of the three child-only bind mountpoints; the child namespace must differ from the collector namespace; and the pinned process handle must revalidate while the child is alive. The test then asks the still-live child to change its process root with `chroot()` (when `CAP_SYS_CHROOT` is available) and requires revalidation to fail with the root-directory-changed error. If that independent capability is unavailable, the process-root subprobe is explicitly reported as not tested while the rest of the namespace experiment continues. It next asks the child to enter a second mount namespace and requires revalidation to fail with the mount-namespace-changed error. Finally it releases and reaps the child and requires another revalidation to fail with the process-exited error. It prints kernel release, architecture, namespace identities, all three mount IDs, and root mount optional propagation fields. If namespace or mount privileges are unavailable, it reports an explicit skip.

This test is not a Docker Engine integration test. It does not establish that `State.Pid` from a Docker Engine is mapped into the collector's procfs namespace or that Engine exec shares the same namespace.

## Experiment requirements and coverage limits

The opt-in test is a first kernel-level probe, not the complete validation matrix. The probe now covers two nested bind layers in addition to the root and outer bind mount. Further testing must cover deeper nested mount layers, PID replacement, supported kernel families, and repeated runs under different mount propagation configurations. The current probe now checks process-root drift when `CAP_SYS_CHROOT` is available, mount-namespace drift, and process-exit invalidation. It does not test PID reuse/replacement. Root-mount descriptor correlation is covered by the probe. It must remain distinct from the ordinary unit-test CI job and must not be reported as passed unless it is actually executed with the opt-in flag.

A full integration test (not a unit-test mock) uses a disposable child process in a distinct private mount namespace:

- Create a private mount namespace and a nested bind mount with a distinct mount ID.
- Keep the child alive and pin it with the existing pidfd/process-root handle.
- From the collector namespace, open a descriptor beneath the child's `/proc/<pid>/root` using the same no-follow traversal rules.
- Read that exact descriptor's `/proc/self/fdinfo/<fd>` ordinary `mnt_id`.
- Read `/proc/<pid>/mountinfo` through the pinned proc directory FD and independently read mountinfo from a helper process known to share the child's namespace.
- Prove whether the descriptor's ordinary mount ID resolves to exactly one record in the target namespace snapshot, and whether it is absent or different in the collector namespace snapshot.
- Repeat with further nested bind mounts, a path on the root filesystem, and PID replacement. The current probe now includes a conditional live-process `chroot()` transition, a mount-namespace transition, and a subsequent child-exit/revalidation check.
- Record kernel release, architecture, mount propagation mode, and test prerequisites. Skip explicitly when required Linux capabilities are unavailable; never convert a skipped integration test into a pass claim.
- Run the same experiment on each supported kernel family before broadening support.

The test must use real mount namespaces and mounts. A mocked `fdinfo` string or synthetic mountinfo fixture cannot establish this kernel/VFS behavior. The new opt-in test is the initial implementation of this requirement, but it does not yet cover the full matrix above.

## Decision gate

Until the integration experiment demonstrates the required relationship:

- PR #53 remains the accepted conservative contract.
- No equality check is removed or weakened.
- No mount IDs are compared across namespaces.
- No path/source string inference is substituted for mount-ID provenance.
- No Runtime Preflight or `SAFE_TO_CONSIDER` behavior changes.
- No installer, Compose, VPS, host, or production actions are permitted by this research stage.

If the experiment does not establish a stable target-namespace mapping, the fallback is to keep the strict PR #53 gate and document the narrower supported profile. A namespace switch (`setns`) on the collector thread is not proposed as a fallback.

## References

- Linux kernel procfs documentation: `/proc/<pid>/mountinfo` describes mount IDs in a process's mount view, and `/proc/<pid>/fdinfo/<fd>` describes the mount ID of the mount containing that file and points to mountinfo: https://docs.kernel.org/filesystems/proc.html
- Linux man-pages, `proc_pid_fdinfo(5)`: https://man7.org/linux/man-pages/man5/proc_pid_fdinfo.5.html
- Existing repository design: `NGINX_CONTAINER_HOSTSIDE_STATX.md`, `NGINX_CONTAINER_ROOT_BINDING.md`, `NGINX_CONTAINER_ROOT_PATH_TRAVERSAL.md`, and `NGINX_CONTAINER_MOUNTINFO_BINDING.md`.

## Scope

Read-only research contract only. No code path, protocol, evidence envelope, Runtime Preflight, `SAFE_TO_CONSIDER`, installer/Compose behavior, backup, reload, rollback, VPS, or production state is modified.
