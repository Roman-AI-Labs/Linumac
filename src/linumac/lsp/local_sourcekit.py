"""Local sourcekit-lsp discovery and endpoint creation."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from linumac.backends.base import LspEndpoint


def find_sourcekit_lsp(extra_path: str | None = None) -> str | None:
    if extra_path:
        expanded = os.path.expanduser(extra_path)
        if os.path.sep in expanded:
            return expanded if os.access(expanded, os.X_OK) else None
        return shutil.which(expanded)
    found = shutil.which("sourcekit-lsp")
    if found:
        return found
    swift = shutil.which("swift")
    if swift:
        candidate = Path(swift).resolve().parent / "sourcekit-lsp"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def local_endpoint(project_root: Path, extra_path: str | None = None) -> LspEndpoint | None:
    binary = find_sourcekit_lsp(extra_path)
    if not binary:
        return None
    return LspEndpoint([binary], cwd=str(project_root))


def local_available(extra_path: str | None = None) -> bool:
    return find_sourcekit_lsp(extra_path) is not None
