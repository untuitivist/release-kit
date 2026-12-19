import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from releasekit import Updater, exclusive


class Deployment(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        for name in ("example.json", "example.py"):
            shutil.copy(Path(__file__).with_name(name), self.base)
        self.app = Updater(self.base / "example.json")
        for hook in ("validate", "activate", "health", "stop"):
            self.app.cfg[hook][0] = sys.executable
        self.live = self.app.root / "public/index.html"
        self.install("v1.0.0")

    def install(self, tag, entry="index.html"):
        path = self.base / "demo.zip"
        with zipfile.ZipFile(path, "w") as package:
            package.writestr(entry, tag)
        return self.app.run("install", path, tag, hashlib.sha256(path.read_bytes()).hexdigest())

    def test_update_and_rollback(self):
        package = self.base / "release.zip"
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("index.html", "updated")
        digest = hashlib.sha256(package.read_bytes()).hexdigest()

        def github(command, *args):
            if command == "view":
                return json.dumps({"tagName": "v2.0.0", "body": "notes",
                                   "assets": [{"name": "app.zip", "digest": "sha256:" + digest}]})
            self.assertEqual(command, "download")
            shutil.copy(package, args[-1])

        with patch.object(self.app, "github", github):
            self.app.run("update")
            self.assertFalse(self.app.check()["available"])
        self.assertEqual(self.live.read_text(), "updated")
        self.app.run("rollback")
        self.assertEqual(self.live.read_text(), "v1.0.0")

    def test_health_failure_and_interruption(self):
        self.app.cfg["timeout"] = .5
        self.app.cfg["health"] = [sys.executable, "-c",
                                  "import sys; sys.exit(sys.argv[1] != 'v1.0.0')", "{version}"]
        with self.assertRaisesRegex(RuntimeError, "Restored"):
            self.install("v2.0.0")
        self.assertEqual(self.live.read_text(), "v1.0.0")
        self.app.save(dict(self.app.status(), pending="v2.0.0"))
        self.live.write_text("interrupted")
        self.assertIsNone(self.app.run("recover")["pending"])
        self.assertEqual(self.live.read_text(), "v1.0.0")

    def test_invalid_candidate_and_lock(self):
        with self.assertRaises(ValueError):
            self.install("v2.0.0", "../escape")
        with self.assertRaises(ValueError):
            self.app.run("install", self.base / "demo.zip", "v2.0.0", "0" * 64)
        with exclusive(self.app.root / "deploy.lock"):
            with self.assertRaisesRegex(RuntimeError, "lock"):
                self.app.run("rollback")
        self.assertEqual(self.live.read_text(), "v1.0.0")

    def test_releases_and_target_rollback(self):
        self.install("v1.1.0")
        self.install("v2.0.0")
        listed = self.app.releases()
        self.assertEqual([r["version"] for r in listed], ["v2.0.0", "v1.1.0", "v1.0.0"])
        self.assertTrue(listed[0]["current"])
        self.assertTrue(listed[1]["previous"])

        st = self.app.run("rollback", tag="v1.0.0")
        self.assertEqual(st["current"], "v1.0.0")
        self.assertEqual(st["previous"], "v2.0.0")
        self.assertEqual(self.live.read_text(), "v1.0.0")

        with self.assertRaises(ValueError):
            self.app.run("rollback", tag="v9.9.9")
        with self.assertRaises(ValueError):
            self.app.run("rollback", tag="../v1.0.0")
