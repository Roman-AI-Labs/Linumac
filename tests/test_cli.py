from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from linumac.backends.registry import register_backend_type
from linumac.cli import main
from linumac.core.artifacts import ArtifactStore
from tests.fake_backend import FakeBackend

register_backend_type("fake", FakeBackend)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env_backup = {k: os.environ.get(k) for k in ("LINUMAC_CONFIG_DIR", "LINUMAC_STATE_DIR")}
        os.environ["LINUMAC_CONFIG_DIR"] = str(self.root / "cfg")
        os.environ["LINUMAC_STATE_DIR"] = str(self.root / "state")

    def tearDown(self):
        for k, v in self.env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_init_doctor_and_backend_management(self):
        project = self.root / "CliDemo"
        code, out, err = self.run_cli("init", str(project), "--name", "CliDemo", "--bundle-id", "com.example.clidemo")
        self.assertEqual(code, 0, err)
        self.assertIn("Created CliDemo", out)
        self.assertTrue((project / "project.yml").is_file())

        code, out, err = self.run_cli("-C", str(project), "doctor", "--json", "--no-probe")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["config"]["project"]["name"], "CliDemo")
        self.assertEqual(report["config_errors"], [])

        code, out, err = self.run_cli(
            "-C", str(project), "backend", "add", "fake", "--type", "fake", "--option", "lines=2"
        )
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("-C", str(project), "backend", "list")
        self.assertEqual(code, 0)
        self.assertIn("fake", out)
        self.assertIn("type=fake", out)

        code, out, err = self.run_cli("-C", str(project), "backend", "test", "fake", "--json")
        self.assertEqual(code, 0, err)
        caps = json.loads(out)
        self.assertTrue(caps["reachable"])

        code, out, err = self.run_cli("-C", str(project), "backend", "remove", "fake")
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("-C", str(project), "backend", "test", "fake")
        self.assertEqual(code, 1)

    def test_local_build_and_export(self):
        project = self.root / "BuildDemo"
        self.run_cli("init", str(project), "--name", "BuildDemo", "--bundle-id", "com.example.builddemo")
        code, out, err = self.run_cli(
            "-C", str(project), "backend", "add", "fake", "--type", "fake", "--option", "lines=2"
        )
        self.assertEqual(code, 0, err)
        code, out, err = self.run_cli("-C", str(project), "build")
        self.assertEqual(code, 0, err + out)
        self.assertIn("[fake] starting build", out)
        self.assertIn("success", out)
        store = ArtifactStore(project)
        builds = store.list()
        self.assertEqual(len(builds), 1)
        rec = builds[0]
        self.assertEqual(rec.status, "success")
        self.assertIsNotNone(store.artifact_file(rec.id))

        # export-ipa by build id with --no-wait (temporary server)
        code, out, err = self.run_cli("-C", str(project), "export-ipa", rec.id, "--no-wait", "--json", "--port", "0")
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertIn("http://", payload["url"])
        self.assertTrue(Path(payload["artifact"]).is_file())

        # export-ipa file path directly
        artifact = store.artifact_file(rec.id)
        code, out, err = self.run_cli("export-ipa", str(artifact), "--no-wait", "--json", "--port", "0")
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertIn("http://", payload["url"])

    def test_import_and_proot_init(self):
        project = self.root / "Imported"
        project.mkdir()
        (project / "Package.swift").write_text("// swift-tools-version: 5.9\n")
        code, out, err = self.run_cli("import", str(project))
        self.assertEqual(code, 0, err)
        self.assertTrue((project / "Linumac.toml").is_file())

        code, out, err = self.run_cli("proot", "init", "--json")
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertIn("proot-distro", data["instructions"])
        self.assertFalse(data["executed"])

        code, out, err = self.run_cli("--version")
        self.assertEqual(code, 0)
        self.assertIn("linumac", out)


if __name__ == "__main__":
    unittest.main()
