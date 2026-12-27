from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

from linumac.backends.base import LspEndpoint
from linumac.core.proc import run_command
from linumac.lsp.broker import LspSession, encode_lsp_message, read_lsp_message
from linumac.proot.detect import detect_environment

FAKE_LSP = r"""
import json, sys
def read_msg():
    headers = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        if line in (b"\r\n", b"\n"):
            break
        k, v = line.decode().split(":", 1)
        headers[k.strip().lower()] = v.strip()
    n = int(headers.get("content-length", "0"))
    body = sys.stdin.buffer.read(n)
    return json.loads(body)
def send(obj):
    b = json.dumps(obj).encode()
    sys.stdout.buffer.write(f"Content-Length: {len(b)}\r\n\r\n".encode() + b)
    sys.stdout.buffer.flush()
while True:
    msg = read_msg()
    if msg is None:
        break
    if msg.get("method") == "initialize":
        send({"jsonrpc": "2.0", "id": msg.get("id"), "result": {"capabilities": {}}})
    elif msg.get("method") == "echo":
        send({"jsonrpc": "2.0", "id": msg.get("id"), "result": msg.get("params")})
    elif msg.get("method") == "exit":
        break
"""


class LspTests(unittest.TestCase):
    def test_framing(self):
        msg = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        encoded = encode_lsp_message(msg)
        self.assertTrue(encoded.startswith(b"Content-Length: "))
        import io

        decoded = read_lsp_message(io.BytesIO(encoded))
        self.assertEqual(decoded, msg)

    def test_broker_session(self):
        messages = []
        got = []
        endpoint = LspEndpoint([sys.executable, "-u", "-c", FAKE_LSP])

        import threading

        event = threading.Event()

        def on_message(m):
            messages.append(m)
            event.set()

        session = LspSession(endpoint, on_message=on_message)
        try:
            self.assertTrue(session.send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}))
            self.assertTrue(event.wait(5.0), "no initialize response")
            self.assertEqual(messages[0]["id"], 1)
            event.clear()
            self.assertTrue(session.send({"jsonrpc": "2.0", "id": 2, "method": "echo", "params": {"x": [1, 2]}}))
            self.assertTrue(event.wait(5.0), "no echo response")
            self.assertEqual(messages[-1]["result"], {"x": [1, 2]})
        finally:
            session.close()
            time.sleep(0.1)


class ProotTests(unittest.TestCase):
    def test_detect_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = detect_environment(Path(tmp))
            info = env.to_dict()
            for key in ("platform", "arch", "python_version", "is_termux", "is_proot", "cpu_count", "mem_total_mb"):
                self.assertIn(key, info)
            self.assertGreater(info["cpu_count"], 0)
            self.assertIn(info["arch"], ("x86_64", "aarch64", "arm64", "armv7l", "i686", "riscv64"))

    def test_bootstrap_script(self):
        from linumac.proot.bootstrap import bootstrap_script, write_termux_launcher

        script = bootstrap_script("debian")
        self.assertIn("proot-distro install debian", script)
        self.assertIn("termux-wake-lock", script)
        self.assertIn("python3", script)
        with tempfile.TemporaryDirectory() as tmp:
            path = write_termux_launcher("debian", Path(tmp) / "launcher.sh")
            self.assertTrue(path.is_file())
            self.assertIn("proot-distro login", path.read_text())


if __name__ == "__main__":
    unittest.main()
