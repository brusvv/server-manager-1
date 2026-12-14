# Bounded host mountinfo collector

**Status:** read-only experimental acquisition helper.

The collector opens only the fixed path `/proc/self/mountinfo` using `O_RDONLY | O_CLOEXEC | O_NOFOLLOW`, verifies that the opened object is a regular proc file, reads at most 256 KiB, decodes strict UTF-8, rejects empty/NUL-containing output, and closes the descriptor on every path.

It does not accept a caller-supplied path, does not execute subprocesses, and does not mutate the host. It does not pin the mount namespace or guarantee that mount topology remains unchanged after the read. The transaction consumer must treat errors as indeterminate.

The container-side counterpart is `VerifiedEngineSession.run_mountinfo()`, which uses one fixed read-only command over the same peer-verified Engine connection and enforces the same output bound.
