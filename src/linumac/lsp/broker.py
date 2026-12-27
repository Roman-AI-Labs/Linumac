"""LSP JSON-RPC stdio framing and subprocess session broker."""

from __future__ import annotations

import json
import os
import subprocess
import threading
from typing import Any, BinaryIO, Callable

from linumac.backends.base import LspEndpoint
from linumac.core.proc import kill_process_group


def encode_lsp_message(message: dict[str, Any]) -> bytes:
    body = json.dumps(message, separators=(",", ":")).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def read_lsp_message(stream: BinaryIO) -> dict[str, Any] | None:
    """Read one Content-Length framed JSON-RPC message from a binary stream."""
    headers: dict[str, str] = {}
    while True:
        line = stream.readline()
        if not line:
            return None
        if line in (b"\r\n", b"\n"):
            break
        try:
            text = line.decode("ascii", errors="replace").strip()
        except Exception:  # noqa: BLE001
            continue
        if ":" in text:
            key, value = text.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    length_str = headers.get("content-length")
    if not length_str:
        return None
    try:
        length = int(length_str)
    except ValueError:
        return None
    body = b""
    while len(body) < length:
        chunk = stream.read(length - len(body))
        if not chunk:
            return None
        body += chunk
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


class LspSession:
    """Spawn an LSP server subprocess and bridge framed JSON-RPC messages."""

    def __init__(
        self,
        endpoint: LspEndpoint,
        *,
        on_message: Callable[[dict[str, Any]], None],
        on_exit: Callable[[int | None], None] | None = None,
    ):
        self.endpoint = endpoint
        self.on_message = on_message
        self.on_exit = on_exit
        self._write_lock = threading.Lock()
        self._closed = threading.Event()
        env = os.environ.copy()
        if endpoint.env:
            env.update(endpoint.env)
        self.proc = subprocess.Popen(
            endpoint.argv,
            cwd=endpoint.cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            bufsize=0,
        )
        self._stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr_thread.start()
        self._reader = threading.Thread(target=self._read_loop, name="linumac-lsp", daemon=True)
        self._reader.start()

    def _drain_stderr(self) -> None:
        assert self.proc.stderr is not None
        try:
            for _ in iter(self.proc.stderr.readline, b""):
                pass
        except Exception:  # noqa: BLE001
            pass

    def _read_loop(self) -> None:
        assert self.proc.stdout is not None
        try:
            while not self._closed.is_set():
                msg = read_lsp_message(self.proc.stdout)
                if msg is None:
                    break
                try:
                    self.on_message(msg)
                except Exception:  # noqa: BLE001
                    pass
        finally:
            try:
                code = self.proc.wait(timeout=1)
            except Exception:  # noqa: BLE001
                code = None
            for stream in (self.proc.stdout, self.proc.stderr):
                try:
                    if stream:
                        stream.close()
                except OSError:
                    pass
            if self.on_exit:
                try:
                    self.on_exit(code)
                except Exception:  # noqa: BLE001
                    pass

    def send(self, message: dict[str, Any]) -> bool:
        if self._closed.is_set() or self.proc.poll() is not None or self.proc.stdin is None:
            return False
        data = encode_lsp_message(message)
        with self._write_lock:
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
                return True
            except (BrokenPipeError, OSError, ValueError):
                return False

    def is_alive(self) -> bool:
        return self.proc.poll() is None and not self._closed.is_set()

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except OSError:
            pass
        kill_process_group(self.proc)
        try:
            self.proc.wait(timeout=1)
        except Exception:  # noqa: BLE001
            pass
