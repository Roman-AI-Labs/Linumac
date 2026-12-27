"""Parsers for xcodebuild/clang/swift diagnostics."""

from __future__ import annotations

import re
from typing import Iterable

from linumac.backends.base import Diagnostic

# Examples:
# /path/File.swift:12:5: error: cannot find 'Foo' in scope
# /path/File.m:12: warning: unused variable 'x'
# File.swift:12:5: note: ...
_DIAG_RE = re.compile(
    r"^(?P<path>[^:\n]+?):(?P<line>\d+)(?::(?P<col>\d+))?:\s*"
    r"(?P<severity>error|warning|note|fatal error):\s*(?P<message>.*)$"
)
# Swift compiler "error: ..." without path; skip unless prefixed.
_UNDEFINED_SYM_RE = re.compile(r"^(?:error|warning):\s+(.*)$")


def parse_xcodebuild_line(line: str) -> Diagnostic | None:
    text = line.strip()
    if not text:
        return None
    m = _DIAG_RE.match(text)
    if m:
        return Diagnostic(
            path=m.group("path").strip(),
            line=int(m.group("line")),
            column=int(m.group("col") or 0),
            severity="error" if "error" in m.group("severity") else m.group("severity"),
            message=m.group("message").strip(),
        )
    return None


def parse_diagnostics(lines: Iterable[str], *, max_count: int = 500) -> list[Diagnostic]:
    seen: set[tuple[str, int, int, str, str]] = set()
    out: list[Diagnostic] = []
    for line in lines:
        diag = parse_xcodebuild_line(line)
        if not diag:
            continue
        key = (diag.path, diag.line, diag.column, diag.severity, diag.message)
        if key in seen:
            continue
        seen.add(key)
        out.append(diag)
        if len(out) >= max_count:
            break
    return out
