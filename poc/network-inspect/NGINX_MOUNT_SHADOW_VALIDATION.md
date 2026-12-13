# NGINX include mount-shadow validation

This document describes one additional read-only check in the experimental
NGINX runtime preflight. It does not authorize configuration changes.

## Problem

A Docker bind mount can correctly map a host include file to the expected
container path while another mount overlays that path inside the container.
Checking only the matching bind mount is therefore insufficient evidence
that the file visible at the runtime path comes from the intended host path.

## Current rule

After finding exactly one bind mount that maps the expected host path to the
expected runtime path, the validator examines every supplied Docker mount
destination (bind, volume, or other mount type).

It blocks when another mount destination:

- is the same as the selected bind mount destination; or
- is nested below the selected bind mount destination and is equal to, or
  an ancestor of, the expected runtime include path.

A mount above the selected bind mount destination is not treated as shadowing:
the selected nested mount is the more specific mount for the target. A sibling
or descendant mount that does not contain the target path is also not treated
as shadowing.

All destinations must be normalized absolute POSIX paths. Malformed mount
records or destinations fail closed.

## Boundaries and limitations

- Evidence is only as trustworthy as the Docker inspect snapshot supplied by
  the caller. The adapter compares snapshots around nginx -T, but this does
  not eliminate every race.
- This is path-overlay analysis, not filesystem inspection. It does not resolve
  symlinks, inspect file types, verify permissions, or prove host-side path
  identity.
- It does not establish Docker daemon/context provenance or identify which
  process serves production traffic.
- It does not inspect NGINX listen, map, or upstream collisions.
- No Docker command, filesystem command, write, backup, reload, or rollback is
  added by this change.

A passing result only means this narrow mount-topology check found no
conflicting overlay in the supplied mount list. It is not apply authorization.
