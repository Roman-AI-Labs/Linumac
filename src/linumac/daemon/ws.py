"""Minimal RFC 6455 WebSocket server connection over stdlib sockets."""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import threading
from typing import Any

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_CONT = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


def compute_accept_key(key: str) -> str:
    digest = hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


class WSConnection:
    def __init__(self, sock: socket.socket, rfile, wfile):
        self.sock = sock
        self.rfile = rfile
        self.wfile = wfile
        self._send_lock = threading.Lock()
        self._closed = False
        self.channels: set[str] = set()

    @classmethod
    def accept(cls, handler: Any) -> "WSConnection":
        key = handler.headers.get("Sec-WebSocket-Key")
        if not key:
            raise ValueError("Missing Sec-WebSocket-Key")
        accept = compute_accept_key(key.strip())
        response = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        )
        handler.wfile.write(response.encode("ascii"))
        handler.wfile.flush()
        conn = cls(handler.connection, handler.rfile, handler.wfile)
        handler.close_connection = True
        return conn

    def _read_exact(self, n: int) -> bytes:
        data = self.rfile.read(n)
        if data is None or len(data) < n:
            raise ConnectionError("socket closed")
        return data

    def _read_frame(self) -> tuple[bool, int, bytes] | None:
        try:
            header = self._read_exact(2)
        except (ConnectionError, OSError, ValueError):
            return None
        b1, b2 = header[0], header[1]
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._read_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read_exact(8))[0]
        if length > 16 * 1024 * 1024:
            raise ValueError("frame too large")
        mask_key = self._read_exact(4) if masked else b""
        payload = self._read_exact(length) if length else b""
        if masked and mask_key:
            payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
        return fin, opcode, payload

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self._closed and opcode != OP_CLOSE:
            return
        header = bytearray()
        header.append(0x80 | opcode)
        n = len(payload)
        if n < 126:
            header.append(n)
        elif n < 65536:
            header.append(126)
            header += struct.pack("!H", n)
        else:
            header.append(127)
            header += struct.pack("!Q", n)
        with self._send_lock:
            try:
                self.sock.sendall(bytes(header) + payload)
            except OSError:
                self._closed = True

    def send_text(self, text: str) -> None:
        self._send_frame(OP_TEXT, text.encode("utf-8"))

    def send_json(self, obj: Any) -> None:
        self.send_text(json.dumps(obj, separators=(",", ":")))

    def send_binary(self, data: bytes) -> None:
        self._send_frame(OP_BINARY, data)

    def ping(self, payload: bytes = b"") -> None:
        self._send_frame(OP_PING, payload)

    def close(self, code: int = 1000, reason: str = "") -> None:
        if self._closed:
            return
        payload = struct.pack("!H", code) + reason.encode("utf-8")[:120]
        self._send_frame(OP_CLOSE, payload)
        self._closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def recv_message(self) -> tuple[int, bytes] | None:
        """Read next complete text/binary message; handles ping/pong/close."""
        fragments: list[bytes] = []
        message_opcode: int | None = None
        while True:
            frame = self._read_frame()
            if frame is None:
                return None
            fin, opcode, payload = frame
            if opcode == OP_PING:
                self._send_frame(OP_PONG, payload)
                continue
            if opcode == OP_PONG:
                continue
            if opcode == OP_CLOSE:
                try:
                    self._send_frame(OP_CLOSE, payload[:2] if len(payload) >= 2 else b"")
                except Exception:  # noqa: BLE001
                    pass
                self._closed = True
                return None
            if opcode in (OP_TEXT, OP_BINARY):
                message_opcode = opcode
                fragments = [payload]
            elif opcode == OP_CONT:
                if message_opcode is None:
                    continue
                fragments.append(payload)
            else:
                continue
            if fin:
                return message_opcode or OP_TEXT, b"".join(fragments)

    def recv_json(self) -> dict[str, Any] | None:
        msg = self.recv_message()
        if msg is None:
            return None
        opcode, payload = msg
        if opcode != OP_TEXT:
            return None
        try:
            data = json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return data if isinstance(data, dict) else None
