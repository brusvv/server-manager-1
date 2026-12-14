# Repeated host/container identity sampling gate

**Status:** experimental pure gate. It is not connected to the Engine evidence transaction, filesystem-profile gate, Runtime Preflight, or any apply path.

## Contract

The caller supplies exactly two host `FilesystemInspection` records and two container records. The gate runs all four cross-pairs:

- host A ↔ container A
- host A ↔ container B
- host B ↔ container A
- host B ↔ container B

The result is `MATCHED` only if all four comparisons return `MATCHED`. Any concrete pair mismatch returns `MISMATCHED`; missing, malformed, or indeterminate evidence returns `INDETERMINATE`. Both non-matched states are blocking outcomes for any future consumer.

Cross-pair comparison matters: comparing only A↔A and B↔B could miss coordinated drift where both sides change between observations. All four combinations require the same aligned `(st_dev, st_ino)` sequence.

## Explicit non-claims

- This module does not collect samples or establish their timestamps/order.
- It does not prove that the samples were obtained in one Engine session.
- It does not pin descriptors or prevent inode reuse.
- It does not eliminate replacement races between individual stat calls.
- It does not authenticate a caller-constructed `EngineMountBindingResult`.
- A `MATCHED` result is consistency evidence only, not atomicity, cryptographic proof, durable identity, or apply authorization.

The next integration stage must perform the actual sequence on one verified Engine session, preserve sample ordering, include filesystem profiles, and revalidate the peer/socket after the final observation.
