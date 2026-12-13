# Read-only NGINX `-T` dump inspector

**Status:** pure parser prototype. It accepts dump text supplied by its caller. It does not execute `nginx -T`, access files, inspect Docker, resolve paths, or mutate configuration.

## Contract

`inspect_nginx_dump(dump, expected_include_path)` reports:

- the number of top-level `stream { }` blocks;
- all parsed `include` directives with their lexical context, source-file marker, and line;
- all `# configuration file …:` source markers, including occurrences of the expected include target;
- exact matches for the caller-supplied absolute include path;
- diagnostics for missing, duplicated, misplaced, malformed, or ambiguous configuration.

The lexer handles comments, quoted strings, escaped characters, braces, semicolons, and the `# configuration file …:` markers emitted by `nginx -T`. It does not count text inside comments or quoted strings as syntax.

The current strict acceptance rule is exactly one top-level `stream { }` block, exactly one literal include of the expected path directly in that `stream` context, and exactly one `nginx -T` source-file marker for the expected included file. A matching include in `http`, a nested `server` context, or any other context is rejected. An include without a declaring source-file marker, or a target that does not appear in the dump's source-file markers exactly once, is rejected.

## Explicit non-goals and limits

- This parser does not prove that the dump is complete, fresh, or from the intended NGINX process/container. The caller must establish provenance and command success.
- It does not prove that a host path maps to the expected container path. That requires an explicit deployment/runtime adapter and independent evidence.
- It compares include arguments literally. It does not expand globs, variables, relative paths, symlinks, or filesystem aliases.
- It does not validate NGINX grammar in full and is not a replacement for `nginx -t`.
- It does not establish ownership, permissions, or collision freedom for every directive in the active configuration.
- It performs no command execution, filesystem access, Docker operation, write, backup, reload, or rollback.

A successful parse is only evidence that the supplied dump has the expected include topology under this narrow contract. It is not authorization to apply an artifact.
