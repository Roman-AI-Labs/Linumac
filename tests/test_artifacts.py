from __future__ import annotations

import hashlib
import tempfile
import unittest
import zipfile
from pathlib import Path

from linumac.core.artifacts import ArtifactStore


class ArtifactTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = ArtifactStore(self.root, keep=2)

    def tearDown(self):
        self.tmp.cleanup()

    def test_build_lifecycle_and_artifact(self):
        rec = self.store.new_build("fake", "Demo", "Debug")
        self.assertEqual(rec.status, "queued")
        self.assertTrue((self.store.builds_dir / rec.id).is_dir())
        artifact_src = Path(self.tmp.name) / "Demo.ipa"
        artifact_src.write_bytes(b"fake ipa contents")
        stored = self.store.add_artifact(rec, artifact_src)
        self.assertEqual(stored.name, "Demo.ipa")
        self.assertEqual(rec.artifact_name, "Demo.ipa")
        self.assertEqual(rec.artifact_size, len(b"fake ipa contents"))
        self.assertEqual(rec.sha256, hashlib.sha256(b"fake ipa contents").hexdigest())
        self.assertEqual(self.store.artifact_file(rec.id), stored)
        # reload persists
        reloaded = ArtifactStore(self.root)
        self.assertEqual(reloaded.get(rec.id).sha256, rec.sha256)
        self.assertEqual(reloaded.artifact_file(rec.id), stored)
        self.assertEqual([r.id for r in reloaded.list()], [rec.id])

    def test_prune(self):
        ids = []
        for i in range(4):
            rec = self.store.new_build("fake", f"App{i}", "Debug")
            rec.status = "success"
            self.store.update(rec)
            ids.append(rec.id)
        self.assertEqual(len(self.store.list()), 4)
        removed = self.store.prune(keep=2)
        self.assertEqual(len(removed), 2)
        self.assertEqual(len(self.store.list()), 2)
        self.assertEqual([r.id for r in self.store.list()], [ids[3], ids[2]])
        self.assertFalse((self.store.builds_dir / ids[0]).exists())

    def test_mark_interrupted(self):
        rec = self.store.new_build("fake", "Demo", "Debug")
        rec.status = "running"
        self.store.update(rec)
        done = self.store.new_build("fake", "Demo", "Debug")
        done.status = "success"
        self.store.update(done)
        reloaded = ArtifactStore(self.root)
        changed = reloaded.mark_interrupted()
        self.assertEqual(changed, [rec.id])
        self.assertEqual(reloaded.get(rec.id).status, "interrupted")
        self.assertEqual(reloaded.get(done.id).status, "success")

    def test_directory_artifact_zipped(self):
        rec = self.store.new_build("fake", "Demo", "Debug")
        app_dir = Path(self.tmp.name) / "Demo.app"
        app_dir.mkdir()
        (app_dir / "Info.plist").write_text("plist")
        stored = self.store.add_artifact(rec, app_dir)
        self.assertTrue(stored.name.endswith(".zip"))
        with zipfile.ZipFile(stored) as zf:
            names = zf.namelist()
        self.assertTrue(any("Demo.app/Info.plist" in n for n in names))


if __name__ == "__main__":
    unittest.main()
