#!/usr/bin/env python3
"""Read-only parser for the textual output of `nginx -T`.

No command execution, filesystem access, path resolution, or configuration
mutation occurs here. The caller supplies the complete dump and the exact
expected include path. Ambiguous or malformed input fails closed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


_MARKER_RE = re.compile(r"^\s*# configuration file (.+):\s*$")


@dataclass(frozen=True)
class _Token:
    value: str
    kind: str
    line: int
    source_file: Optional[str]


@dataclass(frozen=True)
class IncludeDirective:
    path: str
    context: tuple[str, ...]
    source_file: Optional[str]
    line: int


@dataclass(frozen=True)
class NginxDumpInspection:
    valid: bool
    stream_block_count: int
    matching_includes: tuple[IncludeDirective, ...]
    includes: tuple[IncludeDirective, ...]
    configuration_files: tuple[str, ...]
    diagnostics: tuple[str, ...]


def _lex(dump: str) -> tuple[list[_Token], list[str]]:
    tokens: list[_Token] = []
    diagnostics: list[str] = []
    source_file: Optional[str] = None
    line = 1
    i = 0
    n = len(dump)

    while i < n:
        ch = dump[i]
        if ch == "\n":
            line += 1
            i += 1
            continue
        if ch.isspace():
            i += 1
            continue
        if ch == "#":
            start = i
            while i < n and dump[i] != "\n":
                i += 1
            comment = dump[start:i]
            marker = _MARKER_RE.match(comment)
            if marker:
                source_file = marker.group(1).strip()
                if not source_file:
                    diagnostics.append(f"line {line}: empty configuration file marker")
                tokens.append(_Token(source_file, "file_marker", line, source_file))
            continue
        if ch in "{};":
            tokens.append(_Token(ch, ch, line, source_file))
            i += 1
            continue
        if ch == chr(34) or ch == chr(39):
            quote = ch
            token_line = line
            i += 1
            chars: list[str] = []
            closed = False
            while i < n:
                current = dump[i]
                if current == "\n":
                    line += 1
                if current == "\\" and i + 1 < n:
                    i += 1
                    chars.append(dump[i])
                    if dump[i] == "\n":
                        line += 1
                    i += 1
                    continue
                if current == quote:
                    i += 1
                    closed = True
                    break
                chars.append(current)
                i += 1
            if not closed:
                diagnostics.append(f"line {token_line}: unterminated quoted token")
            tokens.append(_Token("".join(chars), "word", token_line, source_file))
            continue

        token_line = line
        start = i
        while i < n and not dump[i].isspace() and dump[i] not in "{};#\\\"'":
            i += 1
        if i == start:
            diagnostics.append(f"line {line}: unexpected character {dump[i]!r}")
            i += 1
        else:
            tokens.append(_Token(dump[start:i], "word", token_line, source_file))

    return tokens, diagnostics


def inspect_nginx_dump(dump: str, expected_include_path: str) -> NginxDumpInspection:
    """Inspect one complete nginx -T dump for one exact stream-context include.

    The expected path is compared literally with the include argument.
    Wildcards, variables, relative paths, duplicate matches, missing markers,
    malformed syntax, and ambiguous stream scope are not normalized or guessed.
    """
    diagnostics: list[str] = []
    if not isinstance(dump, str) or not dump.strip():
        return NginxDumpInspection(False, 0, (), (), (), ("empty nginx dump",))
    if not isinstance(expected_include_path, str) or not expected_include_path.startswith("/"):
        return NginxDumpInspection(
            False, 0, (), (), (), ("expected include path must be a non-empty absolute path",)
        )
    if any(ch in expected_include_path for ch in "*?$"):
        return NginxDumpInspection(
            False, 0, (), (), (), ("expected include path must be literal; glob/variable paths are unsupported",)
        )

    tokens, lex_errors = _lex(dump)
    diagnostics.extend(lex_errors)
    stack: list[str] = []
    pending: list[_Token] = []
    stream_blocks = 0
    includes: list[IncludeDirective] = []
    configuration_files: list[str] = []

    for token in tokens:
        if token.kind == "file_marker":
            # A file marker is metadata, not an nginx directive. Keep every
            # occurrence: repeated source markers can reveal repeated includes.
            configuration_files.append(token.value)
            if pending:
                diagnostics.append(f"line {token.line}: file marker encountered inside an unfinished directive")
            continue
        if token.kind == "word":
            pending.append(token)
            continue
        if token.kind == "{":
            if not pending:
                diagnostics.append(f"line {token.line}: block opener without a directive")
                continue
            block_name = pending[0].value
            if not stack and block_name == "stream":
                stream_blocks += 1
            stack.append(block_name)
            pending.clear()
            continue
        if token.kind == ";":
            if not pending:
                diagnostics.append(f"line {token.line}: empty directive")
                continue
            if pending[0].value == "include":
                if len(pending) != 2:
                    diagnostics.append(
                        f"line {pending[0].line}: include directive must have exactly one path argument"
                    )
                else:
                    includes.append(IncludeDirective(
                        path=pending[1].value,
                        context=tuple(stack),
                        source_file=pending[0].source_file,
                        line=pending[0].line,
                    ))
            pending.clear()
            continue
        if token.kind == "}":
            if pending:
                diagnostics.append(f"line {token.line}: directive missing semicolon before closing brace")
                pending.clear()
            if not stack:
                diagnostics.append(f"line {token.line}: unmatched closing brace")
            else:
                stack.pop()

    if pending:
        diagnostics.append(f"line {pending[0].line}: unterminated directive at end of dump")
    if stack:
        diagnostics.append(f"unclosed configuration blocks: {stack!r}")

    matching = tuple(item for item in includes if item.path == expected_include_path)
    if stream_blocks != 1:
        diagnostics.append(
            f"expected exactly one top-level stream block, found {stream_blocks}"
        )
    if len(matching) != 1:
        diagnostics.append(
            f"expected exactly one include of {expected_include_path!r}, found {len(matching)}"
        )
    elif matching[0].context != ("stream",):
        diagnostics.append(
            f"expected include inside top-level stream context, found context {matching[0].context!r}"
        )
    if matching and any(item.source_file is None for item in matching):
        diagnostics.append("matching include has no nginx -T configuration file source marker")
    target_markers = configuration_files.count(expected_include_path)
    if target_markers != 1:
        diagnostics.append(
            f"expected exactly one nginx -T source marker for {expected_include_path!r}, "
            f"found {target_markers}"
        )

    return NginxDumpInspection(
        valid=not diagnostics,
        stream_block_count=stream_blocks,
        matching_includes=matching,
        includes=tuple(includes),
        configuration_files=tuple(configuration_files),
        diagnostics=tuple(diagnostics),
    )
