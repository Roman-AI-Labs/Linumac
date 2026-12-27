from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

from linumac.backends.registry import register_backend_type
from linumac.config import BackendConfig, load_config, save_config
from linumac.core.artifacts import ArtifactStore
from linumac.daemon.server import LinumacDaemon
from tests.fake_backend import FakeBackend
from tests.fake_device import FakeDeviceProvider
from tests.helpers import RawWSClient, http_json, http_request, make_project, wait_for_build

register_backend_type("fake", FakeBackend)


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env_backup = {k: os.environ.get(k) for k in ("LINUMAC_CONFIG_DIR", "LINUMAC_STATE_DIR")}
        os.environ["LINUMAC_CONFIG_DIR"] = str(Path(self.tmp.name) / "cfg")
        os.environ["LINUMAC_STATE_DIR"] = str(Path(self.tmp.name) / "state")

    def tearDown(self):
        for k, v in self.env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def _configure(self, project: Path, behavior: str = "success") -> None:
        cfg = load_config(project)
        cfg.backends["fake"] = BackendConfig(id="fake", type="fake", options={"behavior": behavior, "lines": 2})
        cfg.build.backend = "fake"
        save_config(cfg, project)

    def test_end_to_end_fake_flow(self):
        project = make_project(Path(self.tmp.name), name="FlowDemo")
        self._configure(project)
        daemon = LinumacDaemon(project, host="127.0.0.1", port=0, quiet=True, watcher=False)
        daemon.start()
        base = daemon.url
        token = daemon.auth.token
        try:
            fake = FakeDeviceProvider()
            daemon.devices.providers = {"fake-device": fake}
            daemon.api.devices = daemon.devices
            daemon.api._invalidate_cache()

            # build
            status, data = http_json(base, "POST", "/api/builds", token=token, body={"scheme": "FlowDemo"})
            self.assertEqual(status, 201)
            bid = data["build_id"]
            rec = wait_for_build(base, token, bid)
            self.assertEqual(rec["status"], "success")
            self.assertEqual(rec["scheme"], "FlowDemo")

            # install + launch
            status, data = http_json(base, "POST", "/api/devices/fake-udid-0001/install", token=token, body={"artifact_id": bid})
            self.assertEqual(status, 200)
            status, data = http_json(base, "POST", "/api/devices/fake-udid-0001/launch", token=token, body={})
            self.assertEqual(status, 200)
            self.assertEqual(fake.launched[-1][1], "com.example.flowdemo")

            # export + download
            status, export = http_json(base, "GET", f"/api/export/{bid}", token=token)
            self.assertEqual(status, 200)
            url_path = "/" + export["url"].split("://", 1)[1].split("/", 1)[1]
            status, headers, raw = http_request(base, "GET", url_path)
            self.assertEqual(status, 200)
            self.assertIn("attachment", headers.get("Content-Disposition", ""))
            self.assertTrue(raw.startswith(b"PK"))

            # state reflects build and devices
            status, state = http_json(base, "GET", "/api/state", token=token)
            self.assertEqual(status, 200)
            self.assertTrue(any(b["id"] == bid for b in state["builds"]))
            self.assertEqual(state["devices"][0]["udid"], "fake-udid-0001")

            # config errors absent
            self.assertEqual(state["config_errors"], [])
        finally:
            daemon.stop()
        self.assertFalse((project / ".linumac" / "daemon.json").exists())

    def test_restart_marks_running_interrupted(self):
        project = make_project(Path(self.tmp.name), name="RestartDemo")
        self._configure(project)
        daemon = LinumacDaemon(project, host="127.0.0.1", port=0, quiet=True, watcher=False)
        daemon.start()
        rec = daemon.store.new_build("fake", "RestartDemo", "Debug")
        rec.status = "running"
        daemon.store.update(rec)
        daemon.stop()
        daemon2 = LinumacDaemon(project, host="127.0.0.1", port=0, quiet=True, watcher=False)
        daemon2.start()
        try:
            self.assertEqual(daemon2.store.get(rec.id).status, "interrupted")
            status, state = http_json(daemon2.url, "GET", "/api/state", token=daemon2.auth.token)
            self.assertEqual(state["builds"][0]["status"], "interrupted")
        finally:
            daemon2.stop()

    def test_fs_events_over_ws_with_watcher(self):
        project = make_project(Path(self.tmp.name), name="WatchDemo")
        self._configure(project)
        daemon = LinumacDaemon(
            project, host="127.0.0.1", port=0, quiet=True, watcher=True,
            watcher_mode="poll", watcher_interval=0.1,
        )
        daemon.start()
        try:
            ws = RawWSClient("127.0.0.1", daemon.port, f"/ws?token={daemon.auth.token}")
            try:
                ws.recv_json()
                ws.send_json({"op": "subscribe", "channel": "fs.events"})
                ws.recv_until(lambda m: m.get("type") == "subscribed")
                status, _ = http_json(
                    daemon.url, "PUT", "/api/files/write", token=daemon.auth.token,
                    body={"path": "Sources/Watched.swift", "content": "let watched = true\n"},
                )
                self.assertEqual(status, 200)
                msg = ws.recv_until(
                    lambda m: m.get("channel") == "fs.events" and any("Watched.swift" in p for p in m.get("paths", [])),
                    timeout=5.0,
                )
                self.assertIn("Watched.swift", " ".join(msg["paths"]))
            finally:
                ws.close()
        finally:
            daemon.stop()

    def test_git_endpoints(self):
        project = make_project(Path(self.tmp.name), name="GitDemo")
        self._configure(project)
        daemon = LinumacDaemon(project, host="127.0.0.1", port=0, quiet=True, watcher=False)
        daemon.start()
        base = daemon.url
        token = daemon.auth.token
        try:
            import subprocess

            def git(*args):
                return subprocess.run(["git", *args], cwd=project, capture_output=True, text=True)
            git("init")
            git("config", "user.email", "test@example.com")
            git("config", "user.name", "Test User")
            git("add", "-A")
            git("commit", "-m", "initial")

            status, data = http_json(base, "GET", "/api/git/status", token=token)
            self.assertEqual(status, 200)
            self.assertTrue(data["is_repo"])
            (project / "Sources" / "ContentView.swift").write_text("import SwiftUI\n// changed\n")
            status, data = http_json(base, "GET", "/api/git/status", token=token)
            self.assertTrue(any(c["path"] == "Sources/ContentView.swift" for c in data["changes"]))
            status, data = http_json(base, "GET", "/api/git/diff?path=Sources/ContentView.swift", token=token)
            self.assertIn("// changed", data["diff"])
            status, data = http_json(base, "POST", "/api/git/commit", token=token, body={"message": "edit view"})
            self.assertEqual(status, 200, data)
            status, data = http_json(base, "POST", "/api/git/branch", token=token, body={"name": "feature", "create": True})
            self.assertEqual(status, 200)
            status, data = http_json(base, "GET", "/api/git/status", token=token)
            self.assertEqual(data["branch"], "feature")
        finally:
            daemon.stop()


if __name__ == "__main__":
    unittest.main()
