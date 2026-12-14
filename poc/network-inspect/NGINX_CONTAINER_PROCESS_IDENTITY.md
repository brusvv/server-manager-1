# Same-session container process identity

**Status:** implementation primitive for the read-only Linux filesystem POC. It validates Docker inspect process identity but does not yet open the process root or collect container path evidence.

## Contract

The persistent peer-verified Engine session binds the initial inspect response to:
- the exact requested 64-character lowercase container ID;
- `State.Running` exactly equal to boolean `true`;
- `State.Pid` as a positive integer (booleans, floats, strings, zero, negatives, and null are rejected);
- the complete validated Engine mount list.

The identity is retained on `VerifiedEngineSession`. After a future collection step, callers must invoke `reinspect_container_process()` on that same session. It requests the same full container ID over the already-verified HTTP connection and requires the container ID, running state, PID, and mount list to remain unchanged. Any malformed response, HTTP failure, or drift returns an invalid result with no identity.

No reconnect, short-ID lookup, PID translation, `NSpid` fallback, or partial-success path is provided.

## Important boundary

This step does **not** prove that the PID still refers to the same process by itself. It binds Docker's reported PID to the same daemon/session/container state. The next integration step must open `pidfd` and the process root using the validated PID, retain the descriptors, and revalidate the pinned process plus this same-session inspect result before accepting evidence.

## Scope

No host/container path collection, statx unique mount-ID integration, evidence envelope/protocol change, Runtime Preflight integration, `SAFE_TO_CONSIDER` changes, VPS access, or production writes.