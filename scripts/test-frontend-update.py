"""Run with /usr/bin/python3 -I scripts/test-frontend-update.py on macOS."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


update = load("frontend-update")
swap = load("swap-frontend").swap


class FrontendTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.client = self.root / "client"
        self.bundle = self.root / "client.bundled"
        self.build = self.root / "build"
        for path, name in [(self.client, "stock"), (self.build, "custom")]:
            (path / "assets").mkdir(parents=True)
            (path / "index.html").write_text(name)
            (path / "assets" / (name + ".js")).write_text(name)
        (self.root / "frontend.patch").write_text("test")

    def test_backup_and_old_chunks_survive_restore(self):
        swap(self.root, self.build)
        self.assertEqual((self.client / "index.html").read_text(), "custom")
        self.assertEqual((self.client / "assets/stock.js").read_text(), "stock")
        self.assertEqual((self.bundle / "index.html").read_text(), "stock")
        swap(self.root, self.bundle)
        self.assertEqual((self.client / "index.html").read_text(), "stock")
        self.assertEqual((self.client / "assets/custom.js").read_text(), "custom")

    def test_failed_copy_leaves_original_usable(self):
        with patch("os.link", side_effect=OSError("disk full")), self.assertRaises(OSError):
            swap(self.root, self.build)
        self.assertEqual((self.client / "index.html").read_text(), "stock")
        self.assertFalse(self.bundle.exists())

    def test_failure_backoff_manual_retry_and_change_detection(self):
        def sync(automatic=True):
            update.sync(self.root, self.root, live=False, automatic=automatic)
        with patch.object(update, "build", side_effect=RuntimeError) as build:
            with self.assertRaises(RuntimeError):
                sync()
            sync()
            build.assert_called_once()
            self.assertFalse((self.root / "installed.json").exists())
            build.side_effect = None
            sync(automatic=False)
            sync()
            self.assertEqual(build.call_count, 2)
            (self.root / "frontend.patch").write_text("new changes")
            sync()
            (self.client / "index.html").write_text("reinstalled")
            sync()
            self.assertEqual(build.call_count, 4)

    def test_restore_pauses_automatic_reinstall(self):
        mask = os.umask(0o077)
        self.addCleanup(os.umask, mask)
        with patch.object(update, "STATE", self.root), patch.object(update, "active", return_value=self.root), \
                patch.dict(os.environ), patch.object(update, "run") as run, patch.object(update, "sync") as sync, \
                patch.object(sys, "argv", ["frontend-update.py", "restore"]):
            update.main()
            self.assertEqual(run.call_args.args[-1], "restore")
            sys.argv[1] = "auto"
            update.main()
            sync.assert_not_called()


if __name__ == "__main__":
    unittest.main()
