"""Remote sourcekit-lsp endpoint proxied over SSH to a Mac backend."""

from __future__ import annotations

from pathlib import Path

from linumac.backends.base import LspEndpoint
from linumac.backends.ssh_mac import SSHMacBackend


def remote_endpoint(backend: SSHMacBackend) -> LspEndpoint | None:
    if not backend.host:
        return None
    # sourcekit-lsp on macOS discovers the Xcode SDK; keep the command minimal.
    return LspEndpoint(backend.ssh_argv() + [backend.target, "sourcekit-lsp"])
