from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

from linumac.backends.registry import register_backend_type
from linumac.config import BackendConfig, load_config, save_config
from linumac.daemon.server import LinumacDaemon
from tests.fake_backend import FakeBackend
from tests.fake_device import FakeDeviceProvider
from tests.helpers import http_json, http_request, make_project, wait_for_build

register_backend_type("fake", FakeBackend)


def make_daemon(project: Path, *, behavior: str = "success", delay: float = 0.0, lines: int = 3, watcher: bool = False) -> LinumacDaemon:
    cfg = load_config(project)
    cfg.backends["fake"] = BackendConfig(
        id="fake", type="fake", options={"behavior": behavior, "delay": delay, "lines": lines}
    )
    cfg.build.backend = "fake"
    save_config(cfg, project)
    daemon = LinumacDaemon(project, host="127.0.0.1", port=0, quiet=True, watcher=watcher, watcher_interval=0.1)
    daemon.start()
    return daemon


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.env_backup = {k: os.environ.get(k) for k in ("LINUMAC_CONFIG_DIR", "LINUMAC_STATE_DIR")}
        os.environ["LINUMAC_CONFIG_DIR"] = str(Path(cls.tmp.name) / "cfg")
        os.environ["LINUMAC_STATE_DIR"] = str(Path(cls.tmp.name) / "state")
        cls.project = make_project(Path(cls.tmp.name), name="ApiDemo")
        cls.daemon = make_daemon(cls.project)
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

    def test_static_and_auth(self):
        # Static shell is accessible without auth
        status, headers, body = http_request(self.base, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Linumac", body)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        status, _headers, body = http_request(self.base, "GET", "/manifest.webmanifest")
        self.assertEqual(status, 200)
        self.assertIn(b"standalone", body)
        status, _h, _b = http_request(self.base, "GET", "/app.js")
        self.assertEqual(status, 200)
        status, _h, _b = http_request(self.base, "GET", "/../Linumac.toml")
        self.assertIn(status, (403, 404))

        # API requires auth
        status, _h, _b = http_request(self.base, "GET", "/api/state")
        self.assertEqual(status, 401)
        status, _h, _b = http_request(self.base, "GET", "/api/state", token="wrong")
        self.assertEqual(status, 401)
        status, data = http_json(self.base, "GET", "/api/state", token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(data["project"]["name"], "ApiDemo")
        self.assertEqual(data["daemon"]["port"], self.daemon.port)
        self.assertIn("backends", data)

        # Token bootstrap sets cookie and redirects
        req = urllib.request.Request(f"{self.base}/?token={self.token}")
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None
        opener = urllib.request.build_opener(NoRedirect)
        try:
            opener.open(req, timeout=10)
            self.fail("expected redirect")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 302)
            self.assertEqual(exc.headers.get("Location"), "/")
            cookie = exc.headers.get("Set-Cookie", "")
            self.assertIn("HttpOnly", cookie)
            self.assertIn("SameSite=Strict", cookie)
            cookie_value = cookie.split(";", 1)[0]
        status, _h, _b = http_request(self.base, "GET", "/api/state", headers={"Cookie": cookie_value})
        self.assertEqual(status, 200)
        # bad token bootstrap
        status, _h, _b = http_request(self.base, "GET", "/?token=nope")
        self.assertEqual(status, 403)

        # Origin checks for state-changing requests
        status, _h, _b = http_request(
            self.base, "PUT", "/api/config", token=self.token, body={"ui": {"theme": "dark"}},
            headers={"Origin": "http://evil.example"},
        )
        self.assertEqual(status, 403)
        status, _h, _b = http_request(
            self.base, "PUT", "/api/config", token=self.token, body={"ui": {"theme": "dark"}},
            headers={"Origin": self.base},
        )
        self.assertEqual(status, 200)

    def test_files_api(self):
        status, data = http_json(self.base, "GET", "/api/files/tree", token=self.token)
        self.assertEqual(status, 200)
        paths = [e["path"] for e in data["entries"]]
        self.assertIn("Sources/ContentView.swift", paths)
        status, data = http_json(
            self.base, "GET", "/api/files/read?path=Sources/ContentView.swift", token=self.token
        )
        self.assertEqual(status, 200)
        self.assertIn("import SwiftUI", data["content"])
        status, data = http_json(
            self.base, "PUT", "/api/files/write", token=self.token,
            body={"path": "Sources/NewView.swift", "content": "import SwiftUI\nstruct NewView {}\n"},
        )
        self.assertEqual(status, 200)
        status, data = http_json(
            self.base, "GET", "/api/files/read?path=Sources/NewView.swift", token=self.token
        )
        self.assertIn("NewView", data["content"])
        status, data = http_json(
            self.base, "POST", "/api/files/create", token=self.token,
            body={"path": "Sources/Extra", "kind": "dir"},
        )
        self.assertEqual(status, 201)
        status, data = http_json(
            self.base, "POST", "/api/files/rename", token=self.token,
            body={"src": "Sources/NewView.swift", "dst": "Sources/Extra/Renamed.swift"},
        )
        self.assertEqual(status, 200)
        status, data = http_json(
            self.base, "POST", "/api/files/search", token=self.token, body={"query": "NewView"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(data["results"]), 1)
        self.assertEqual(data["results"][0]["path"], "Sources/Extra/Renamed.swift")
        status, data = http_json(
            self.base, "POST", "/api/files/delete", token=self.token, body={"path": "Sources/Extra"}
        )
        self.assertEqual(status, 200)
        # Path traversal
        status, _h, _b = http_request(self.base, "GET", "/api/files/read?path=../../etc/passwd", token=self.token)
        self.assertEqual(status, 403)
        status, _h, _b = http_request(self.base, "POST", "/api/files/delete", token=self.token, body={"path": ".."})
        self.assertIn(status, (400, 403))

    def test_build_success_and_artifact(self):
        status, data = http_json(self.base, "POST", "/api/builds", token=self.token, body={"backend": "fake"})
        self.assertEqual(status, 201)
        bid = data["build_id"]
        rec = wait_for_build(self.base, self.token, bid)
        self.assertEqual(rec["status"], "success", rec)
        self.assertEqual(rec["artifact_name"], "ApiDemo.ipa")
        self.assertTrue(rec["sha256"])
        status, _h, raw = http_request(self.base, "GET", f"/api/builds/{bid}/artifact", token=self.token)
        self.assertEqual(status, 200)
        self.assertTrue(raw.startswith(b"PK"))
        status, log = http_json(self.base, "GET", f"/api/builds/{bid}/log", token=self.token)
        # log endpoint returns text/plain -> http_json returns decoded text
        self.assertIn("[fake] starting build", log)
        status, data = http_json(self.base, "GET", "/api/builds", token=self.token)
        self.assertTrue(any(b["id"] == bid for b in data["builds"]))

    def test_build_failure_and_diagnostics(self):
        # Switch backend behavior temporarily through API PUT
        status, _ = http_json(
            self.base, "PUT", "/api/backends/fake", token=self.token, body={"behavior": "fail"}
        )
        self.assertEqual(status, 200)
        try:
            status, data = http_json(self.base, "POST", "/api/builds", token=self.token, body={})
            bid = data["build_id"]
            rec = wait_for_build(self.base, self.token, bid)
            self.assertEqual(rec["status"], "failed")
            self.assertEqual(len(rec["diagnostics"]), 2)
            self.assertEqual(rec["diagnostics"][0]["severity"], "error")
            status, data = http_json(self.base, "GET", f"/api/builds/{bid}/artifact", token=self.token)
            self.assertEqual(status, 404)
        finally:
            http_json(self.base, "PUT", "/api/backends/fake", token=self.token, body={"behavior": "success"})

    def test_build_cancel(self):
        status, _ = http_json(
            self.base, "PUT", "/api/backends/fake", token=self.token, body={"behavior": "cancel", "delay": 0.0}
        )
        self.assertEqual(status, 200)
        try:
            status, data = http_json(self.base, "POST", "/api/builds", token=self.token, body={})
            bid = data["build_id"]
            time.sleep(0.15)
            status, data = http_json(self.base, "POST", f"/api/builds/{bid}/cancel", token=self.token, body={})
            self.assertEqual(status, 200)
            rec = wait_for_build(self.base, self.token, bid)
            self.assertEqual(rec["status"], "cancelled")
        finally:
            http_json(self.base, "PUT", "/api/backends/fake", token=self.token, body={"behavior": "success"})

    def test_backend_crud_and_workflow(self):
        status, data = http_json(
            self.base, "POST", "/api/backends", token=self.token,
            body={"id": "gh-test", "type": "github-actions", "repo": "owner/app", "workflow": "ios.yml"},
        )
        self.assertEqual(status, 201)
        status, data = http_json(self.base, "GET", "/api/backends", token=self.token)
        ids = [b["id"] for b in data["backends"]]
        self.assertIn("gh-test", ids)
        status, data = http_json(
            self.base, "PUT", "/api/backends/gh-test", token=self.token, body={"artifact_name": "my-ipa"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["backend"]["options"]["artifact_name"], "my-ipa")
        status, data = http_json(self.base, "POST", "/api/backends/fake/test", token=self.token, body={})
        self.assertEqual(status, 200)
        self.assertTrue(data["capabilities"]["reachable"])
        status, data = http_json(self.base, "POST", "/api/backends/gh-test/workflow", token=self.token, body={})
        self.assertEqual(status, 200)
        self.assertTrue((self.project / ".github" / "workflows" / "ios.yml").is_file())
        self.assertIn("xcodebuild", (self.project / ".github" / "workflows" / "ios.yml").read_text())
        status, data = http_json(self.base, "DELETE", "/api/backends/gh-test", token=self.token)
        self.assertEqual(status, 200)
        status, _ = http_json(self.base, "POST", "/api/backends", token=self.token, body={"id": "bad", "type": "nope"})
        self.assertEqual(status, 400)

    def test_config_api(self):
        status, data = http_json(self.base, "GET", "/api/config", token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(data["config"]["project"]["name"], "ApiDemo")
        status, data = http_json(
            self.base, "PUT", "/api/config", token=self.token,
            body={"project": {"name": "Renamed"}, "build": {"configuration": "Release"}},
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["config"]["project"]["name"], "Renamed")
        self.assertEqual(data["config"]["build"]["configuration"], "Release")
        # restore
        http_json(
            self.base, "PUT", "/api/config", token=self.token,
            body={"project": {"name": "ApiDemo"}, "build": {"configuration": "Debug"}},
        )
        status, data = http_json(
            self.base, "PUT", "/api/config", token=self.token, body={"build": {"backend": "missing"}}
        )
        self.assertEqual(status, 400)
        http_json(self.base, "PUT", "/api/config", token=self.token, body={"build": {"backend": "fake"}})

    def test_devices_and_export(self):
        fake = FakeDeviceProvider()
        self.daemon.devices.providers = {"fake-device": fake}
        self.daemon.api.devices = self.daemon.devices
        self.daemon.api._invalidate_cache()

        status, data = http_json(self.base, "GET", "/api/devices?refresh=1", token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(len(data["devices"]), 1)
        self.assertEqual(data["devices"][0]["udid"], "fake-udid-0001")
        self.assertIn("fake-device", data["providers"])

        # create a successful build for artifact
        status, data = http_json(self.base, "POST", "/api/builds", token=self.token, body={})
        bid = data["build_id"]
        rec = wait_for_build(self.base, self.token, bid)
        self.assertEqual(rec["status"], "success")

        status, data = http_json(
            self.base, "POST", "/api/devices/fake-udid-0001/install", token=self.token,
            body={"artifact_id": bid},
        )
        self.assertEqual(status, 200, data)
        self.assertTrue(data["installed"])
        self.assertEqual(len(fake.installed), 1)
        self.assertTrue(fake.installed[0][1].endswith(".ipa"))

        status, data = http_json(
            self.base, "POST", "/api/devices/fake-udid-0001/launch", token=self.token,
            body={"bundle_id": "com.example.demo"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(fake.launched[-1], ("fake-udid-0001", "com.example.demo"))

        status, data = http_json(self.base, "POST", "/api/devices/fake-udid-0001/pair", token=self.token, body={})
        self.assertEqual(status, 200)
        self.assertEqual(fake.paired, ["fake-udid-0001"])

        status, data = http_json(self.base, "GET", "/api/devices/fake-udid-0001/crashes", token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(len(data["crashes"]), 2)

        # install with unknown artifact
        status, data = http_json(
            self.base, "POST", "/api/devices/fake-udid-0001/install", token=self.token,
            body={"artifact_id": "nope"},
        )
        self.assertEqual(status, 404)

        # Export payload + tokenized download
        status, data = http_json(self.base, "GET", f"/api/export/{bid}", token=self.token)
        self.assertEqual(status, 200)
        self.assertIn(f"/export/{bid}?token=", data["url"])
        self.assertTrue(data["qr_svg"].startswith("<svg"))
        url_path = data["url"].split("://", 1)[1]
        url_path = "/" + url_path.split("/", 1)[1]
        status, _h, raw = http_request(self.base, "GET", url_path)
        self.assertEqual(status, 200)
        self.assertTrue(raw.startswith(b"PK"))
        status, _h, _b = http_request(self.base, "GET", f"/export/{bid}?token=bad")
        self.assertEqual(status, 401)

    def test_templates_and_unknown_routes(self):
        status, data = http_json(self.base, "GET", "/api/templates", token=self.token)
        self.assertEqual(status, 200)
        self.assertIn("swiftui-app", data["templates"])
        status, data = http_json(self.base, "GET", "/api/nope", token=self.token)
        self.assertEqual(status, 404)
        status, data = http_json(self.base, "GET", "/api/git/status", token=self.token)
        self.assertEqual(status, 200)
        self.assertFalse(data["is_repo"])


if __name__ == "__main__":
    unittest.main()
