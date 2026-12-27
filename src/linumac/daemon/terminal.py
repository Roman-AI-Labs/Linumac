"""Terminal session manager bridged to WebSocket channels."""

from __future__ import annotations

import threading
from typing import Any

from linumac.core.proc import TerminalSession
from linumac.daemon.hub import Hub
from linumac.util import new_id


class TerminalManager:
    def __init__(self, project_root, hub: Hub):
        self.project_root = project_root
        self.hub = hub
        self._lock = threading.RLock()
        self._sessions: dict[str, TerminalSession] = {}

    def create(
        self,
        *,
        cwd: str | None = None,
        argv: list[str] | None = None,
        rows: int = 24,
        cols: int = 80,
    ) -> dict[str, Any]:
        sid = new_id("t")
        channel = f"terminal.{sid}"

        def on_output(data: bytes) -> None:
            self.hub.publish(channel, {"type": "output", "data": data.decode("utf-8", errors="replace")})

        def on_exit() -> None:
            self.hub.publish(channel, {"type": "exit"})

        session = TerminalSession(
            argv,
            cwd=cwd or str(self.project_root),
            on_output=on_output,
            rows=rows,
            cols=cols,
        )
        with self._lock:
            self._sessions[sid] = session
        # Emit exit when the session process ends.
        def wait_exit() -> None:
            while session.is_alive() and sid in self._sessions:
                threading.Event().wait(0.3)
            on_exit()

        threading.Thread(target=wait_exit, daemon=True).start()
        return {"session_id": sid, "channel": channel, "mode": session.mode, "pid": session.pid}

    def write(self, session_id: str, data: str) -> bool:
        session = self._sessions.get(session_id)
        if not session:
            return False
        session.write(data)
        return True

    def resize(self, session_id: str, rows: int, cols: int) -> bool:
        session = self._sessions.get(session_id)
        if not session:
            return False
        session.resize(rows, cols)
        return True

    def close(self, session_id: str) -> bool:
        with self._lock:
            session = self._sessions.pop(session_id, None)
        if not session:
            return False
        session.close()
        return True

    def close_all(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            session.close()
