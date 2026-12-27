from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from linumac.core.fs import FileService, FileWatcher
from linumac.core.project import PathJail, PathJailError


class FileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "proj"
        self.root.mkdir()
        (self.root / "Sources").mkdir()
        (self.root / "Sources" / "App.swift").write_text("import SwiftUI\nlet greeting = \"Hello\"\n")
        (self.root / "README.md").write_text("# Demo\nhello world\n")
        (self.root / ".git").mkdir()
        (self.root / ".git" / "config").write_text("secret")
        (self.root / "binary.bin").write_bytes(b"\x00\x01\x02")
        self.fs = FileService(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_jail_rejects_escapes(self):
        jail = PathJail(self.root)
        with self.assertRaises(PathJailError):
            jail.resolve("../outside")
        with self.assertRaises(PathJailError):
            jail.resolve("/etc/passwd")
        with self.assertRaises(PathJailError):
            jail.resolve(".")
        self.assertEqual(jail.resolve("Sources/App.swift"), self.root / "Sources" / "App.swift")
        # symlink escape
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("secret")
        link = self.root / "escape.txt"
        os.symlink(outside, link)
        with self.assertRaises(PathJailError):
            jail.resolve("escape.txt")
        with self.assertRaises(PathJailError):
            self.fs.read("escape.txt")
        # Deleting the symlink itself is allowed without following it
        target = jail.resolve_for_delete("escape.txt")
        self.assertEqual(target, link)
        with self.assertRaises(PathJailError):
            jail.resolve_for_delete("..")
        with self.assertRaises(PathJailError):
            jail.resolve_for_delete("Sources/../../x")

    def test_tree_and_ignores(self):
        entries = self.fs.tree()
        paths = [e["path"] for e in entries]
        self.assertIn("Sources", paths)
        self.assertIn("Sources/App.swift", paths)
        self.assertIn("README.md", paths)
        self.assertNotIn(".git", paths)
        self.assertNotIn(".git/config", paths)

    def test_read_write_create_rename_delete(self):
        data = self.fs.read("Sources/App.swift")
        self.assertFalse(data["binary"])
        self.assertIn("import SwiftUI", data["content"])
        binary = self.fs.read("binary.bin")
        self.assertTrue(binary["binary"])
        self.fs.write("Sources/New.swift", "let x = 1\n")
        self.assertEqual(self.fs.read("Sources/New.swift")["content"], "let x = 1\n")
        self.fs.create("Sources/Sub", kind="dir")
        self.assertTrue((self.root / "Sources" / "Sub").is_dir())
        self.fs.create("Sources/Sub/File.swift", content="// hi")
        self.assertTrue((self.root / "Sources" / "Sub" / "File.swift").is_file())
        with self.assertRaises(FileExistsError):
            self.fs.create("Sources/Sub/File.swift")
        self.fs.rename("Sources/Sub/File.swift", "Sources/Sub/Renamed.swift")
        self.assertFalse((self.root / "Sources" / "Sub" / "File.swift").exists())
        self.assertTrue((self.root / "Sources" / "Sub" / "Renamed.swift").exists())
        self.fs.delete("Sources/Sub")
        self.assertFalse((self.root / "Sources" / "Sub").exists())
        with self.assertRaises(FileNotFoundError):
            self.fs.delete("nope.txt")

    def test_search(self):
        results = self.fs.search("hello")
        paths = {r["path"] for r in results}
        self.assertEqual(paths, {"README.md", "Sources/App.swift"})
        results = self.fs.search("HELLO", case_sensitive=True)
        self.assertEqual(results, [])
        results = self.fs.search(r"let\s+\w+", regex=True)
        self.assertEqual(results[0]["path"], "Sources/App.swift")
        self.assertEqual(results[0]["line"], 2)
        with self.assertRaises(ValueError):
            self.fs.search("(", regex=True)

    def test_poll_watcher(self):
        events: list[dict] = []
        ev = threading.Event()

        def cb(event):
            events.append(event)
            ev.set()

        watcher = FileWatcher(self.root, cb, mode="poll", interval=0.1)
        watcher.start()
        self.assertEqual(watcher.active_mode, "poll")
        try:
            (self.root / "new.txt").write_text("hi")
            self.assertTrue(ev.wait(3.0), "watcher did not report change")
            self.assertTrue(any("new.txt" in e["paths"] for e in events))
        finally:
            watcher.stop()

    def test_auto_watcher(self):
        events: list[dict] = []
        ev = threading.Event()

        def cb(event):
            events.append(event)
            ev.set()

        watcher = FileWatcher(self.root, cb, mode="auto", interval=0.1)
        watcher.start()
        self.assertIn(watcher.active_mode, ("inotify", "poll"))
        try:
            (self.root / "auto.txt").write_text("hi")
            self.assertTrue(ev.wait(3.0), f"watcher ({watcher.active_mode}) did not report change")
        finally:
            watcher.stop()


if __name__ == "__main__":
    unittest.main()
