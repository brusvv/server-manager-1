#!/usr/bin/env python3
"""Conservative collision checks for a candidate NGINX stream include."""
from __future__ import annotations
import ipaddress
from dataclasses import dataclass
from nginx_config_inspector import _lex

@dataclass(frozen=True)
class StreamListen:
    address: str
    port: int
    transport: str
    source_file: str | None
    line: int

@dataclass(frozen=True)
class StreamSymbols:
    listens: tuple[StreamListen, ...]
    map_variables: tuple[tuple[str, str | None, int], ...]
    upstreams: tuple[tuple[str, str | None, int], ...]

@dataclass(frozen=True)
class StreamConflictResult:
    valid: bool
    conflicts: tuple[str, ...]
    diagnostics: tuple[str, ...]
    active_symbols: StreamSymbols
    candidate_symbols: StreamSymbols


def _listen_endpoint(raw: str, options: list[str], source_file: str | None,
                     line: int) -> tuple[StreamListen | None, str | None]:
    if raw.startswith("unix:"):
        return None, None
    transport = "udp" if ("udp" in options or "quic" in options) else "tcp"
    if raw.startswith("["):
        close = raw.find("]")
        if close < 0 or close + 1 >= len(raw) or raw[close + 1] != ":":
            return None, f"line {line}: malformed IPv6 listen endpoint {raw!r}"
        host, port_text = raw[1:close], raw[close + 2:]
    elif ":" in raw:
        host, port_text = raw.rsplit(":", 1)
    else:
        host, port_text = "*", raw
    if not port_text.isdigit():
        return None, f"line {line}: non-numeric listen port in {raw!r}"
    port = int(port_text)
    if not 1 <= port <= 65535:
        return None, f"line {line}: listen port outside 1..65535: {raw!r}"
    if host in ("", "*", "0.0.0.0", "::"):
        address = "*"
    else:
        try:
            address = str(ipaddress.ip_address(host))
        except ValueError:
            address = "*"  # unresolved hostname: conservatively assume wildcard
    return StreamListen(address, port, transport, source_file, line), None


def _extract(text: str, *, candidate: bool) -> tuple[StreamSymbols, list[str]]:
    tokens, diagnostics = _lex(text)
    stack = ["stream"] if candidate else []
    pending = []
    listens, maps, upstreams = [], [], []
    server_blocks = 0
    for token in tokens:
        if token.kind == "file_marker":
            continue
        if token.kind == "word":
            pending.append(token)
            continue
        if token.kind == "{":
            if not pending:
                diagnostics.append(f"line {token.line}: block opener without directive")
                continue
            name, args = pending[0].value, pending[1:]
            if name == "stream" and (candidate or stack):
                diagnostics.append(f"line {token.line}: nested stream block is unsupported")
            if name == "server" and tuple(stack) == ("stream",):
                server_blocks += 1
            if name == "map" and tuple(stack) == ("stream",):
                if len(args) != 2 or not args[1].value.startswith("$") or len(args[1].value) < 2:
                    diagnostics.append(f"line {pending[0].line}: malformed stream map declaration")
                else:
                    maps.append((args[1].value[1:], pending[0].source_file, pending[0].line))
            if tuple(stack) == ("stream",) and name == "upstream":
                if len(args) != 1 or not args[0].value:
                    diagnostics.append(f"line {pending[0].line}: malformed stream upstream declaration")
                else:
                    upstreams.append((args[0].value, pending[0].source_file, pending[0].line))
            stack.append(name)
            pending.clear()
            continue
        if token.kind == ";":
            if not pending:
                diagnostics.append(f"line {token.line}: empty directive")
                continue
            if tuple(stack) == ("stream", "server") and pending[0].value == "listen":
                if len(pending) < 2:
                    diagnostics.append(f"line {pending[0].line}: listen directive has no endpoint")
                else:
                    parsed, error = _listen_endpoint(
                        pending[1].value, [item.value for item in pending[2:]],
                        pending[0].source_file, pending[0].line)
                    if error:
                        diagnostics.append(error)
                    elif parsed is not None:
                        listens.append(parsed)
            pending.clear()
            continue
        if token.kind == "}":
            if pending:
                diagnostics.append(f"line {token.line}: directive missing semicolon")
                pending.clear()
            if not stack:
                diagnostics.append(f"line {token.line}: unmatched closing brace")
            elif candidate and len(stack) == 1:
                diagnostics.append(f"line {token.line}: candidate closes its enclosing stream context")
            else:
                stack.pop()
    if pending:
        diagnostics.append(f"line {pending[0].line}: unterminated directive")
    expected_depth = 1 if candidate else 0
    if len(stack) != expected_depth:
        diagnostics.append(f"unbalanced stream configuration contexts: {stack!r}")
    if candidate and server_blocks == 0:
        diagnostics.append("candidate include has no stream server block")
    if candidate and not listens:
        diagnostics.append("candidate include has no parseable stream listen directive")
    return StreamSymbols(tuple(listens), tuple(maps), tuple(upstreams)), diagnostics


def _listen_overlaps(left: StreamListen, right: StreamListen) -> bool:
    if left.port != right.port or left.transport != right.transport:
        return False
    return left.address == "*" or right.address == "*" or left.address == right.address


def inspect_stream_conflicts(active_nginx_dump: str,
                             candidate_include: str,
                             *,
                             exclude_source_file: str | None = None) -> StreamConflictResult:
    """Compare active stream symbols with a candidate include; fail closed.

    When replacing an already-loaded managed include, exclude only declarations
    attributed to that exact nginx -T source marker. All other active sources
    remain in the collision set.
    """
    active, active_errors = _extract(active_nginx_dump, candidate=False)
    if exclude_source_file is not None:
        if not isinstance(exclude_source_file, str) or not exclude_source_file.startswith("/"):
            active_errors.append("excluded source file must be an absolute path")
        else:
            active = StreamSymbols(
                tuple(item for item in active.listens if item.source_file != exclude_source_file),
                tuple(item for item in active.map_variables if item[1] != exclude_source_file),
                tuple(item for item in active.upstreams if item[1] != exclude_source_file),
            )
    candidate, candidate_errors = _extract(candidate_include, candidate=True)
    diagnostics = active_errors + [f"candidate: {item}" for item in candidate_errors]
    conflicts = []
    for new in candidate.listens:
        for old in active.listens:
            if _listen_overlaps(new, old):
                conflicts.append(
                    f"listen collision: candidate {new.address}:{new.port}/{new.transport} "
                    f"(line {new.line}) overlaps active {old.address}:{old.port}/{old.transport} "
                    f"({old.source_file or 'unknown source'}:{old.line})")
    for index, left in enumerate(candidate.listens):
        for right in candidate.listens[index + 1:]:
            if _listen_overlaps(left, right):
                conflicts.append(
                    f"duplicate candidate listen: {left.address}:{left.port}/{left.transport} "
                    f"at line {left.line} overlaps another candidate listener at line {right.line}")
    active_maps = {name: (source, line) for name, source, line in active.map_variables}
    for name, _source, line in candidate.map_variables:
        if name in active_maps:
            old_source, old_line = active_maps[name]
            conflicts.append(
                "map variable collision: $" + name + " already declared at "
                + f"{old_source or 'unknown source'}:{old_line}; candidate line {line}")
    active_upstreams = {name: (source, line) for name, source, line in active.upstreams}
    for name, _source, line in candidate.upstreams:
        if name in active_upstreams:
            old_source, old_line = active_upstreams[name]
            conflicts.append(
                f"upstream name collision: {name!r} already declared at "
                f"{old_source or 'unknown source'}:{old_line}; candidate line {line}")
    for label, declarations in (("map variable", candidate.map_variables),
                                ("upstream", candidate.upstreams)):
        seen = set()
        for name, _source, line in declarations:
            if name in seen:
                conflicts.append(f"duplicate candidate {label} {name!r} at line {line}")
            seen.add(name)
    for label, declarations in (("map variable", active.map_variables),
                                ("upstream", active.upstreams)):
        seen = set()
        for name, _source, line in declarations:
            if name in seen:
                diagnostics.append(f"active configuration has duplicate {label} {name!r} at line {line}")
            seen.add(name)
    return StreamConflictResult(not diagnostics and not conflicts, tuple(conflicts),
                                tuple(diagnostics), active, candidate)
