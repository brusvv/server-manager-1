# NGINX stream include collision inspector

**Status:** pure, read-only collision-analysis prototype. It accepts a caller-supplied active `nginx -T` dump and candidate stream-context include text. It performs no Docker, NGINX, filesystem, or network operations.

## Symbols checked

- **`listen` endpoints:** extracts stream `server` listen directives and compares transport, port, and address overlap. A bare port, `*`, `0.0.0.0`, and `::` are treated as wildcard bindings. Exact IP matches on the same port/transport collide. UDP and TCP are distinct. Unix sockets are outside this TCP/UDP listener comparison.
- **Map variables:** compares the variable declared as the second argument of `map`. It checks both HTTP and stream map declarations because variable names are treated as a shared namespace for this preflight.
- **Upstream names:** compares upstream identifiers declared directly in stream context.
- **Duplicate declarations:** duplicate map variables or upstream names inside the candidate are rejected; duplicate active declarations are reported as diagnostics.

## Conservative behavior

An unresolved hostname in an active or candidate `listen` directive is treated as a wildcard address. IPv4 and IPv6 wildcard binds are also conservatively treated as overlapping on the same port and transport. This can produce false-positive blocks (for example, where an explicit `ipv6only` setting would make listeners independent), but avoids silently assuming that two listeners are disjoint.

Malformed listen endpoints, unbalanced blocks, malformed map/upstream declarations, a candidate without a stream server/listen directive, and unsupported nested stream wrappers fail closed. Candidate content is expected to be the renderer's stream-context fragment, without an outer `stream {}` block.

## Boundaries

- This is a lexical, targeted symbol extractor, not a complete NGINX AST or semantic validator.
- It does not interpret every NGINX directive, include expansion rule, socket option, `reuseport`, `ipv6only`, `bind`, DNS resolution, or runtime binding behavior.
- It does not replace `nginx -t` against a complete candidate configuration.
- It does not prove that the dump is complete, fresh, or belongs to the traffic-serving master process.
- It is not yet wired into the Docker runtime adapter or `SAFE_TO_CONSIDER` preflight result; callers must invoke it explicitly. This PR adds the pure inspector and its tests only.
- It performs no writes, backups, reloads, rollback, installer/Compose integration, or apply authorization.

A passing result means only that this narrow parser found no collisions in the supplied text. It is not a deployment approval.
