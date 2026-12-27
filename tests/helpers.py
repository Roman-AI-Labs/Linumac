"""Shared test helpers: HTTP client, raw WebSocket client, temp projects."""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from linumac.core.project import scaffold_project


def make_project(root: Path, template: str = "swiftui-app", name: str = "Demo") -> Path:
    project = root / name
    scaffold_project(project, template=template, name=name, bundle_id=f"com.example.{name.lower()}", team_id="TEAM123456")
    return project


def http_request(
    base_url: str,
    method: str,
    path: str,
    *,
    token: str | None = None,
    body: Any = None,
    headers: dict[str, str] | None = None,
    raw_body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    url = base_url.rstrip("/") + path
    data = raw_body
    req_headers = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    if token:
        req_headers.setdefault("Authorization", f"Bearer {token}")
    req = urllib.request.Request(url, data=data, method=method, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def http_json(base_url: str, method: str, path: str, **kwargs: Any) -> tuple[int, Any]:
    status, _headers, raw = http_request(base_url, method, path, **kwargs)
    try:
        return status, json.loads(raw.decode("utf-8"))
    except ValueError:
        return status, raw.decode("utf-8", errors="replace")


def wait_for_build(base_url: str, token: str, build_id: str, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status, data = http_json(base_url, "GET", f"/api/builds/{build_id}", token=token)
        if status == 200 and data["build"]["status"] in ("success", "failed", "cancelled", "interrupted"):
            return data["build"]
        time.sleep(0.05)
    raise TimeoutError(f"build {build_id} did not finish")


class RawWSClient:
    """Minimal masked WebSocket client for tests."""

    def __init__(self, host: str, port: int, path: str, headers: dict[str, str] | None = None, timeout: float = 5.0):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {host}:{port}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
        ]
        for k, v in (headers or {}).items():
            lines.append(f"{k}: {v}")
        request = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
        self.sock.sendall(request)
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("closed during handshake")
            buf += chunk
        head, rest = buf.split(b"\r\n\r\n", 1)
        self.handshake = head.decode("latin1")
        self._buf = rest
        if " 101 " not in self.handshake.splitlines()[0]:
            self.sock.close()
            raise ConnectionError(f"handshake failed: {self.handshake}")

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("socket closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def send_json(self, obj: Any) -> None:
        payload = json.dumps(obj).encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack("!H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack("!Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + mask + masked)

    def recv_json(self, timeout: float = 5.0) -> dict[str, Any]:
        self.sock.settimeout(timeout)
        while True:
            b1, b2 = self._read_exact(2)
            opcode = b1 & 0x0F
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            payload = self._read_exact(length) if length else b""
            if opcode == 0x8:
                raise ConnectionError("close frame")
            if opcode == 0x9:
                continue
            if opcode in (0x1, 0x2):
                return json.loads(payload.decode("utf-8"))

    def recv_until(self, predicate, timeout: float = 5.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        seen: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            msg = self.recv_json(timeout=max(0.1, deadline - time.monotonic()))
            seen.append(msg)
            if predicate(msg):
                return msg
        raise TimeoutError(f"predicate not matched; saw {seen}")

    def close(self) -> None:
        try:
            mask = os.urandom(4)
            payload = struct.pack("!H", 1000)
            masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            self.sock.sendall(bytes([0x88, 0x80 | len(payload)]) + mask + masked)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
