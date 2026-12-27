"""LSP session manager: tiered local sourcekit-lsp or SSH Mac proxy."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from linumac.backends.base import LspEndpoint
from linumac.backends.ssh_mac import SSHMacBackend
from linumac.config import LinumacConfig
from linumac.daemon.hub import Hub
from linumac.lsp.broker import LspSession
from linumac.lsp.local_sourcekit import find_sourcekit_lsp, local_endpoint
from linumac.lsp.remote_proxy import remote_endpoint
from linumac.util import new_id


class LspError(Exception):
    pass


class LspSessionManager:
    def __init__(self, project_root: Path, config: LinumacConfig, hub: Hub):
        self.project_root = Path(project_root).expanduser().resolve()
        self.config = config
        self.hub = hub
        self._lock = threading.RLock()
        self._sessions: dict[str, LspSession] = {}
        self._meta: dict[str, dict[str, Any]] = {}

    def set_config(self, config: LinumacConfig) -> None:
        self.config = config

    def local_available(self) -> bool:
        return find_sourcekit_lsp() is not None

    def _choose_endpoint(self, prefer: str, backend_id: str | None) -> tuple[LspEndpoint, dict[str, Any]]:
        backend: SSHMacBackend | None = None
        if backend_id:
            bcfg = self.config.backends.get(backend_id)
            if not bcfg or bcfg.type != "ssh-mac":
                raise LspError(f"Backend '{backend_id}' is not an ssh-mac backend")
            from linumac.backends.registry import create_backend

            candidate = create_backend(backend_id, bcfg, self.project_root, self.config)
            if isinstance(candidate, SSHMacBackend):
                backend = candidate
        else:
            # Prefer configured default ssh-mac backend for remote LSP.
            for bid, bcfg in self.config.backends.items():
                if bcfg.type == "ssh-mac":
                    from linumac.backends.registry import create_backend

                    candidate = create_backend(bid, bcfg, self.project_root, self.config)
                    if isinstance(candidate, SSHMacBackend):
                        backend = candidate
                        break

        order = ["remote", "local"] if prefer == "remote" else ["local", "remote"]
        if prefer == "auto":
            has_ios = (self.project_root / "project.yml").is_file() or any(self.project_root.glob("*.xcodeproj"))
            order = ["remote", "local"] if (has_ios and backend) else ["local", "remote"]
        for mode in order:
            if mode == "local":
                endpoint = local_endpoint(self.project_root)
                if endpoint:
                    return endpoint, {"mode": "local", "backend": None, "command": endpoint.argv}
            else:
                if backend:
                    endpoint = remote_endpoint(backend)
                    if endpoint:
                        return endpoint, {"mode": "remote", "backend": backend.id, "command": endpoint.argv}
        if prefer == "local":
            raise LspError("sourcekit-lsp is not installed locally")
        if prefer == "remote":
            raise LspError("No ssh-mac backend configured for remote LSP")
        raise LspError("LSP unavailable: no local sourcekit-lsp and no ssh-mac backend configured")

    def create(self, *, prefer: str = "auto", backend_id: str | None = None) -> dict[str, Any]:
        endpoint, meta = self._choose_endpoint(prefer, backend_id)
        sid = new_id("lsp")
        channel = f"lsp.{sid}"

        def on_message(msg: dict[str, Any]) -> None:
            self.hub.publish(channel, {"type": "message", "message": msg})

        def on_exit(code: int | None) -> None:
            self.hub.publish(channel, {"type": "exit", "code": code})

        session = LspSession(endpoint, on_message=on_message, on_exit=on_exit)
        with self._lock:
            self._sessions[sid] = session
            info = {"session_id": sid, "channel": channel, **{k: v for k, v in meta.items() if k != "command"}}
            self._meta[sid] = info
        return info

    def send(self, session_id: str, message: dict[str, Any]) -> bool:
        session = self._sessions.get(session_id)
        if not session:
            return False
        return session.send(message)

    def close(self, session_id: str) -> bool:
        with self._lock:
            session = self._sessions.pop(session_id, None)
            self._meta.pop(session_id, None)
        if not session:
            return False
        session.close()
        return True

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(v) for v in self._meta.values()]

    def close_all(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
            self._meta.clear()
        for session in sessions:
            session.close()
