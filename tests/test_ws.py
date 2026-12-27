from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

from linumac.backends.registry import register_backend_type
from linumac.config import BackendConfig, load_config, save_config
from linumac.daemon.server import LinumacDaemon
from tests.fake_backend import FakeBackend
from tests.fake_device import FakeDeviceProvider
from tests.helpers import RawWSClient, http_json, make_project, wait_for_build

register_backend_type("fake", FakeBackend)


class WsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.env_backup = {k: os.environ.get(k) for k in ("LINUMAC_CONFIG_DIR", "LINUMAC_STATE_DIR")}
        os.environ["LINUMAC_CONFIG_DIR"] = str(Path(cls.tmp.name) / "cfg")
        os.environ["LINUMAC_STATE_DIR"] = str(Path(cls.tmp.name) / "state")
        cls.project = make_project(Path(cls.tmp.name), name="WsDemo")
        cfg = load_config(cls.project)
        cfg.backends["fake"] = BackendConfig(
            id="fake", type="fake", options={"behavior": "success", "delay": 0.05, "lines": 5}
        )
        cfg.build.backend = "fake"
        save_config(cfg, cls.project)
        cls.daemon = LinumacDaemon(cls.project, host="127.0.0.1", port=0, quiet=True, watcher=False)
        cls.daemon.start()
        cls.host = "127.0.0.1"
        cls.port = cls.daemon.port
        cls.base = cls.daemon.url
        cls.token = cls.daemon.auth.token

    @classmethod
    def tearDownClass(cls):
        cls.daemon.stop()
        for k, v in cls.env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        cls.tmp.cleanup()

    def test_ws_auth_and_origin(self):
        with self.assertRaises(ConnectionError):
            RawWSClient(self.host, self.port, "/ws")
        with self.assertRaises(ConnectionError):
            RawWSClient(self.host, self.port, "/ws?token=wrong")
        with self.assertRaises(ConnectionError):
            RawWSClient(self.host, self.port, f"/ws?token={self.token}", headers={"Origin": "http://evil.example"})
        ws = RawWSClient(self.host, self.port, f"/ws?token={self.token}", headers={"Origin": self.base})
        try:
            welcome = ws.recv_json()
            self.assertEqual(welcome["type"], "welcome")
            ws.send_json({"op": "ping"})
            pong = ws.recv_until(lambda m: m.get("type") == "pong")
            self.assertEqual(pong["type"], "pong")
        finally:
            ws.close()

    def test_ws_build_stream(self):
        ws = RawWSClient(self.host, self.port, f"/ws?token={self.token}")
        try:
            ws.recv_json()  # welcome
            ws.send_json({"op": "subscribe", "channel": "builds"})
            ws.recv_until(lambda m: m.get("type") == "subscribed" and m.get("channel") == "builds")
            status, data = http_json(self.base, "POST", "/api/builds", token=self.token, body={})
            self.assertEqual(status, 201)
            bid = data["build_id"]
            ws.send_json({"op": "subscribe", "channel": f"build.log.{bid}"})
            log_msg = ws.recv_until(
                lambda m: m.get("channel") == f"build.log.{bid}" and m.get("type") == "log",
                timeout=5.0,
            )
            self.assertIn("line", log_msg)
            final_msg = ws.recv_until(
                lambda m: m.get("channel") == "builds"
                and m.get("type") == "update"
                and m.get("build", {}).get("id") == bid
                and m.get("build", {}).get("status") == "success",
                timeout=5.0,
            )
            self.assertEqual(final_msg["build"]["status"], "success")
            rec = wait_for_build(self.base, self.token, bid)
            self.assertEqual(rec["status"], "success")
        finally:
            ws.close()

    def test_ws_terminal_session(self):
        status, info = http_json(self.base, "POST", "/api/terminal/sessions", token=self.token, body={"rows": 24, "cols": 80})
        self.assertEqual(status, 201)
        channel = info["channel"]
        sid = info["session_id"]
        ws = RawWSClient(self.host, self.port, f"/ws?token={self.token}")
        try:
            ws.recv_json()
            ws.send_json({"op": "subscribe", "channel": channel})
            ws.recv_until(lambda m: m.get("type") == "subscribed" and m.get("channel") == channel)
            marker = "linumac-terminal-test"
            ws.send_json({"op": "input", "channel": channel, "data": f"echo {marker}\n"})
            out = ws.recv_until(
                lambda m: m.get("channel") == channel and m.get("type") == "output" and marker in m.get("data", ""),
                timeout=8.0,
            )
            self.assertIn(marker, out["data"])
            ws.send_json({"op": "resize", "channel": channel, "rows": 30, "cols": 100})
        finally:
            ws.close()
            http_json(self.base, "DELETE", f"/api/terminal/sessions/{sid}", token=self.token)

    def test_ws_device_logs(self):
        fake = FakeDeviceProvider()
        self.daemon.devices.providers = {"fake-device": fake}
        self.daemon.api.devices = self.daemon.devices
        self.daemon.api._invalidate_cache()
        udid = "fake-udid-0001"
        channel = f"device.logs.{udid}"
        ws = RawWSClient(self.host, self.port, f"/ws?token={self.token}")
        try:
            ws.recv_json()
            ws.send_json({"op": "subscribe", "channel": channel})
            msg = ws.recv_until(
                lambda m: m.get("channel") == channel and m.get("type") == "log",
                timeout=5.0,
            )
            self.assertIn("[fake-syslog]", msg["line"])
            ws.send_json({"op": "unsubscribe", "channel": channel})
            ws.recv_until(lambda m: m.get("type") == "unsubscribed" and m.get("channel") == channel)
        finally:
            ws.close()


if __name__ == "__main__":
    unittest.main()
