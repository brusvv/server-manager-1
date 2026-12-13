# NGINX stream include collision inspector

**Status:** pure, read-only collision-analysis prototype. It accepts a caller-supplied active `nginx -T` dump and candidate stream-context include text. It performs no Docker, NGINX, filesystem, or network operations.

## Symbols checked

- **`listen` endpoints:** extracts stream `server` listen directives and compares transport, port, and address overlap. A bare port, `*`, `0.0.0.0`, and `::` are treated as wildcard bindings. Exact IP matches on the same port/transport collide. UDP and TCP are distinct. Unix sockets are outside this TCP/UDP listener comparison.
- **Map variables:** compares the variable declared as the second argument of `map` in stream context only. HTTP and stream map modules use separate context-specific variable registration APIs, so an HTTP map with the same spelling is not treated as a stream collision.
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
- It is wired into the read-only runtime preflight. The caller must supply the rendered candidate include; a missing/empty candidate blocks `SAFE_TO_CONSIDER`.
- When replacing the currently loaded managed include, declarations attributed to the exact expected runtime include source marker are excluded from the active-symbol set to avoid self-collision. No other source is excluded.
- The active-dump parser remains lexical and does not expand arbitrary nested/glob/variable includes or infer their inherited context. Therefore this gate only checks symbols it can positively attribute from the supplied dump; it is not a complete include-graph collision proof. The inspector remains a narrow read-only analysis component; the runtime adapter forwards caller-supplied candidate text.
- It performs no writes, backups, reloads, rollback, installer/Compose integration, or apply authorization.

A passing result means only that this narrow parser found no collisions in the supplied text. It is not a deployment approval.

## NGINX reference basis

The official documentation places `ngx_stream_map_module` in stream context and `ngx_http_map_module` in HTTP context. Their implementations register variables through separate `ngx_stream_add_variable()` and `ngx_http_add_variable()` APIs. See [stream map module](https://nginx.org/en/docs/stream/ngx_stream_map_module.html), [HTTP map module](https://nginx.org/en/docs/http/ngx_http_map_module.html), [stream variable registration](https://github.com/nginx/nginx/blob/master/src/stream/ngx_stream_variables.c), and [HTTP map implementation](https://nginx.googlesource.com/nginx/%2B/refs/tags/nginx-1.2.4/src/http/modules/ngx_http_map_module.c).
