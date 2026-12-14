# Process-root handle implementation boundary

PR #46 introduces a small host-side primitive only: `open_process_root_handle(pid)` acquires a pidfd, opens `/proc/<pid>` as a directory FD, reads the process start-time identity through that FD, opens and retains `ns/mnt` and `root`, and rechecks the pidfd, process identity, namespace identity, and root identity before returning.

The `pidfd` is opened before the numeric procfs lookup. If the original process exits and its PID is reused during acquisition, the pidfd becomes readable and acquisition fails rather than accepting the replacement. The proc directory FD is retained so later checks do not resolve `/proc/<pid>` again by name.

`root_fd` is opened by intentionally following exactly one procfs magic link (`root`) relative to the retained proc directory FD. `ns/mnt` is similarly opened intentionally and retained as an nsfs FD. The helper does not follow arbitrary links in the target filesystem.

`ProcessRootHandle.revalidate()` is mandatory after any future path collection. It checks pidfd liveness, start time, mount namespace identity, and current process root identity. A failure is fatal. Callers must also compare `mount_namespace_identity` with the namespace identity obtained through the verified Engine exec session.

Scope remains deliberately narrow: this helper does not know Docker container identity, does not call the Engine API, does not walk paths, does not invoke `statx`, does not change the evidence envelope, and does not authorize configuration changes. The caller must obtain the PID from a same-session inspect result for the exact full container ID; remote/rootless/ambiguous Engine PID mappings remain unsupported.

The unit test opens the current test process's root through procfs on Linux and revalidates the retained descriptors. This is not yet a Docker integration test and does not establish Engine PID mapping semantics.