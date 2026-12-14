# Container descriptor mount-ID binding to Engine mountinfo

**Status:** read-only Linux POC stage stacked on PR #52. Not integrated into the evidence envelope, Runtime Preflight, or any installer path.

## Purpose

PR #52 collects ordinary \`mnt_id\` values from the collector's configured procfs \`fdinfo\` view and \`STATX_MNT_ID_UNIQUE\` values from the exact opened descriptors. Those values must not be joined to an arbitrary mountinfo snapshot.

This stage binds the ordinary descriptor mount IDs to one bounded \`run_mountinfo_snapshot()\` result obtained through the same still-open \`VerifiedEngineSession\`.

## Required namespace proof

The binding is accepted only when all three identities match exactly as \`(st_dev, st_ino)\`:

1. The mount namespace of the collector as exposed by the validated \`proc_root/self/ns/mnt\` procfs view. This is the namespace in which the collector reads \`/proc/self/fdinfo/<fd>\` and obtains ordinary \`mnt_id\`.
2. The mount namespace identity pinned for the target container process by PR #51.
3. The mount namespace identity framed before and after the Engine-side mountinfo read by \`VerifiedEngineSession.run_mountinfo_snapshot()\`.

If the collector runs in a different mount namespace from the target container process, the operation fails closed. It does not attempt to translate IDs, infer a mapping from path strings, or compare numeric IDs across namespaces.

This is intentionally restrictive. A future design may add a separately verified namespace-local descriptor probe, but it must not weaken this equality gate by assuming that host and container mount IDs are interchangeable.

## Snapshot parser

The parser consumes the Engine session's \`SMNS1\` / \`SMNS1-END\` framing and strictly parses Linux mountinfo records:

- positive mount and parent IDs;
- numeric \`major:minor\`;
- absolute root and mountpoint fields;
- exactly one \`-\` separator;
- the required post-separator filesystem type, source, and super-options;
- duplicate mount IDs rejected;
- kernel octal escapes decoded only for space, tab, newline, and backslash;
- unknown optional fields preserved rather than rejected.

The Engine namespace identity must be unchanged across the snapshot. Output must be bounded, successful, have exit code zero, and have empty stderr.

## Binding result

Every PR #52 component's ordinary mount ID must occur exactly once in the parsed same-namespace Engine mountinfo snapshot. The binding preserves the exact mountinfo entry for each root-to-leaf component.

Every reported PR #52 mount boundary is checked against adjacent component observations, including transitions where only \`STATX_MNT_ID_UNIQUE\` changed. Unique mount IDs remain descriptor-local evidence: they are retained but are not compared to ordinary mountinfo IDs because mountinfo does not expose \`STATX_MNT_ID_UNIQUE\`.

The verified container root is revalidated after the mountinfo read. The collector mount namespace is also sampled again and must remain unchanged.

## Failure conditions

- Closed/unverified root or invalid PR #52 collection.
- Container ID mismatch or malformed/alignment errors in component/mount-ID arrays.
- Missing or malformed collector, target, or Engine mount namespace identity.
- Collector/target/Engine namespace mismatch.
- Failed, oversized, malformed, or stderr-producing Engine mountinfo operation.
- Unstable namespace framing or malformed/duplicate mountinfo records.
- Any descriptor mount ID absent from the same-namespace mountinfo.
- Boundary records inconsistent with adjacent component observations.
- Root revalidation failure or collector namespace drift.

## Scope and limitations

- Read-only metadata; no file contents, subprocesses outside the existing fixed Engine operation, Docker CLI, writes, or filesystem mutation.
- No comparison of mount IDs across namespaces and no translation of IDs.
- This stage proves that descriptor mount IDs can be interpreted against this exact namespace snapshot; it does not authorize a mount or path for modification.
- Engine mount records (\`Mounts\` from Inspect) and mountinfo entries remain different evidence. Their path/source relationship still requires the separate Engine mount binding contract.
- The snapshot is not an atomic filesystem transaction. Mount topology may change after the final sample.
- No evidence envelope/protocol integration, Runtime Preflight change, \`SAFE_TO_CONSIDER\` change, installer/Compose integration, VPS access, or production action.
- No real Docker integration claim is made by unit tests.

## Linux format reference

The parser follows the documented \`/proc/<pid>/mountinfo\` record layout. The mount ID is meaningful relative to the process mount namespace, may be reused after unmount, and is associated with \`/proc/<pid>/fdinfo/<fd>\` records for that process.

- Linux kernel documentation: https://docs.kernel.org/filesystems/proc.html
- \`proc_pid_mountinfo(5)\`: https://man7.org/linux/man-pages/man5/proc_pid_mountinfo.5.html
- \`proc_pid_fdinfo(5)\`: https://man7.org/linux/man-pages/man5/proc_pid_fdinfo.5.html
