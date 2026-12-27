from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from linumac.config import (
    BackendConfig,
    LinumacConfig,
    default_project_config,
    load_config,
    save_config,
    validate_config,
)
from linumac.core.project import (
    PathJail,
    PathJailError,
    ProjectError,
    detect_project_kind,
    import_project,
    list_templates,
    scaffold_project,
)


class ConfigTests(unittest.TestCase):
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

    def test_roundtrip_toml(self):
        cfg = default_project_config("My App", "com.example.myapp", template="swiftui-app", team_id="TEAM123")
        cfg.backends["mac"] = BackendConfig(
            id="mac",
            type="ssh-mac",
            options={
                "host": "mac.local",
                "user": "builder",
                "port": 2222,
                "identity": "~/.ssh/id_ed25519",
                "use_xcodegen": True,
                "export_method": "development",
                "extra_list": ["a", "b"],
            },
        )
        cfg.backends["gh"] = BackendConfig(id="gh", type="github-actions", options={"repo": "me/app"})
        cfg.build.backend = "mac"
        cfg.build.configuration = "Release"
        cfg.build.prune_keep = 7
        path = self.root / "Linumac.toml"
        cfg.save(path)
        loaded = LinumacConfig.from_file(path)
        self.assertEqual(loaded.project.name, "My App")
        self.assertEqual(loaded.project.bundle_id, "com.example.myapp")
        self.assertEqual(loaded.project.team_id, "TEAM123")
        self.assertEqual(loaded.build.backend, "mac")
        self.assertEqual(loaded.build.configuration, "Release")
        self.assertEqual(loaded.build.prune_keep, 7)
        self.assertEqual(loaded.backends["mac"].options["port"], 2222)
        self.assertIs(loaded.backends["mac"].options["use_xcodegen"], True)
        self.assertEqual(loaded.backends["mac"].options["extra_list"], ["a", "b"])
        self.assertEqual(loaded.backends["gh"].type, "github-actions")
        self.assertEqual(loaded.ui.theme, "dark")
        self.assertEqual(validate_config(loaded), [])

    def test_precedence_user_vs_project(self):
        user_dir = self.root / "cfg"
        user_dir.mkdir(parents=True)
        user_cfg = default_project_config("UserDefault", "com.example.user", team_id="USERTEAM")
        user_cfg.build.backend = "gh"
        user_cfg.backends["gh"] = BackendConfig(id="gh", type="github-actions", options={"repo": "me/app"})
        user_cfg.backends["mac"] = BackendConfig(id="mac", type="ssh-mac", options={"host": "user-mac.local"})
        save_config(user_cfg, self.root)  # writes Linumac.toml at root, not user config
        user_cfg.path = user_dir / "config.toml"
        user_cfg.save(user_dir / "config.toml")

        project = self.root / "proj"
        project.mkdir()
        proj_cfg = default_project_config("ProjApp", "com.example.proj")
        proj_cfg.backends["mac"] = BackendConfig(id="mac", type="ssh-mac", options={"host": "proj-mac.local"})
        save_config(proj_cfg, project)

        loaded = load_config(project)
        self.assertEqual(loaded.project.name, "ProjApp")
        self.assertEqual(loaded.project.team_id, "USERTEAM")  # filled from user config
        self.assertEqual(loaded.build.backend, "gh")  # filled from user config
        self.assertEqual(loaded.backends["mac"].options["host"], "proj-mac.local")
        self.assertIn("gh", loaded.backends)

    def test_validation(self):
        cfg = default_project_config("App", "com.example.app")
        cfg.build.backend = "missing"
        cfg.build.configuration = "Staging"
        cfg.backends["x"] = BackendConfig(id="x", type="bogus")
        errors = validate_config(cfg)
        self.assertTrue(any("build.backend" in e for e in errors))
        self.assertTrue(any("configuration" in e for e in errors))
        self.assertTrue(any("unknown type" in e for e in errors))

    def test_templates_available(self):
        templates = list_templates()
        for name in ("swiftui-app", "uikit-app", "swift-package", "empty"):
            self.assertIn(name, templates)

    def test_scaffold_swiftui(self):
        project = self.root / "My App"
        cfg = scaffold_project(project, template="swiftui-app", name="MyApp", bundle_id="com.example.myapp", team_id="TEAM1")
        self.assertEqual(cfg.project.name, "MyApp")
        self.assertEqual(cfg.project.scheme, "MyApp")
        self.assertTrue((project / "Linumac.toml").is_file())
        self.assertTrue((project / "project.yml").is_file())
        self.assertTrue((project / "Sources" / "MyAppApp.swift").is_file())
        self.assertTrue((project / "Sources" / "ContentView.swift").is_file())
        self.assertTrue((project / "Tests" / "MyAppTests.swift").is_file())
        content = (project / "project.yml").read_text()
        self.assertIn("PRODUCT_BUNDLE_IDENTIFIER: com.example.myapp", content)
        self.assertIn("DEVELOPMENT_TEAM: \"TEAM1\"", content)
        self.assertIn("Hello, MyApp!", (project / "Sources" / "ContentView.swift").read_text())
        self.assertIn(".linumac/", (project / ".gitignore").read_text())
        # non-empty dir without force fails
        with self.assertRaises(ProjectError):
            scaffold_project(project, template="swiftui-app")
        # force succeeds
        scaffold_project(project, template="empty", force=True)

    def test_scaffold_other_templates(self):
        for template, expected in (
            ("uikit-app", "Sources/AppDelegate.swift"),
            ("swift-package", "Package.swift"),
            ("empty", "README.md"),
        ):
            project = self.root / f"proj-{template}"
            cfg = scaffold_project(project, template=template, name="DemoApp", bundle_id="com.example.demo")
            self.assertTrue((project / expected).is_file(), expected)
            if template == "swift-package":
                pkg = (project / "Package.swift").read_text()
                self.assertIn('name: "DemoApp"', pkg)
                self.assertIn(".iOS(.v16)", pkg)
                self.assertTrue((project / "Sources" / "DemoApp" / "DemoApp.swift").is_file())
            self.assertEqual(cfg.project.template, template)

    def test_unknown_template(self):
        with self.assertRaises(ProjectError):
            scaffold_project(self.root / "x", template="does-not-exist")

    def test_import_project(self):
        project = self.root / "Existing"
        project.mkdir()
        (project / "project.yml").write_text("name: ExistingApp\n")
        self.assertEqual(detect_project_kind(project), ("project.yml", "ExistingApp"))
        cfg = import_project(project)
        self.assertEqual(cfg.project.name, "ExistingApp")
        self.assertEqual(cfg.project.template, "existing")
        self.assertTrue((project / "Linumac.toml").is_file())
        with self.assertRaises(ProjectError):
            import_project(project)
        import_project(project, force=True)

        empty = self.root / "Empty"
        empty.mkdir()
        with self.assertRaises(ProjectError):
            import_project(empty)


if __name__ == "__main__":
    unittest.main()
