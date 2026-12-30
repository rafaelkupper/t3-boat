"""Replay real Git patches from simulated guests without writing the source checkout."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "bin"), *sys.path]):
    from boat_results import combine


class ResultsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        for name in ("left", "right"):
            (self.repo / name).write_text("old\n")
        self.git("add", ".")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", "commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD").decode().strip()
        self.plan = "a" * 64

    def test_fifty_slots_can_be_collected(self):
        self.assertEqual(len(combine(self.root, self.plan, 50)["packages"]), 50)
        with self.assertRaises(ValueError):
            combine(self.root, self.plan, 51)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo)

    def save(self, slot, name, **extra):
        out = self.root / "jobs" / str(slot)
        out.mkdir(parents=True, exist_ok=True)
        job = dict(plan=self.plan, slot=slot, base=self.base, repository=str(self.repo),
                   phase="closed", outcome="completed")
        job.update(extra)
        source = self.repo / name
        source.write_text(f"package {slot}\n")
        data = self.git("diff", "--binary", "--full-index")
        (out / "changes.patch").write_bytes(data)
        job["patch_sha256"] = hashlib.sha256(data).hexdigest()
        (out / "job.json").write_text(json.dumps(job))
        source.write_text("old\n")
        return out

    def test_clean_batch_is_replayable_at_recorded_base_without_mutating_checkout(self):
        self.save(1, "left")
        self.save(2, "right")
        (self.repo / "local").write_text("preserved")
        self.git("add", "local")
        index = self.git("write-tree")
        result = combine(self.root, self.plan, 2)
        self.assertTrue(result["ready"])
        self.assertEqual(self.git("write-tree"), index)
        self.assertEqual(self.git("diff"), b"")
        self.git("apply", "--check", result["patch"])
        self.git("apply", result["patch"])
        self.assertEqual((self.repo / "left").read_text(), "package 1\n")
        self.assertEqual((self.repo / "right").read_text(), "package 2\n")

    def test_missing_failed_or_conflicting_slots_never_return_a_partial_patch(self):
        self.save(1, "left")
        self.assertFalse(combine(self.root, self.plan, 2)["ready"])
        self.save(2, "right", outcome="unverified")
        self.assertFalse(combine(self.root, self.plan, 2)["ready"])
        self.save(2, "left")
        conflict = combine(self.root, self.plan, 2)
        self.assertEqual(conflict["conflict"], 2)
        self.assertNotIn("patch", conflict)
        self.assertEqual(self.git("status", "--porcelain"), b"")

    def update_export(self, out):
        job = json.loads((out / "job.json").read_bytes())
        job["patch_sha256"] = hashlib.sha256((out / "changes.patch").read_bytes()).hexdigest()
        (out / "job.json").write_text(json.dumps(job))

    def test_patch_must_still_match_export_and_followups_get_distinct_results(self):
        out = self.save(1, "left", phase="captured")
        first = combine(self.root, self.plan, 1)
        patch_file = out / "changes.patch"
        patch_file.write_bytes(patch_file.read_bytes().replace(b"+package 1", b"+revised"))
        self.assertFalse(combine(self.root, self.plan, 1)["ready"])
        self.update_export(out)
        second = combine(self.root, self.plan, 1)
        self.assertNotEqual(first["patch"], second["patch"])
        self.assertIn(b"+package 1", Path(first["patch"]).read_bytes())
        self.assertIn(b"+revised", Path(second["patch"]).read_bytes())

    def test_empty_workspaces_can_return_new_files_or_just_text(self):
        out = self.save(1, "left", repository=None, base=None)
        patch_file = out / "changes.patch"
        patch_file.write_bytes(b"")
        self.update_export(out)
        result = combine(self.root, self.plan, 1)
        self.assertTrue(result["ready"])
        self.assertNotIn("patch", result)
        patch_file.write_text("diff --git a/new b/new\nnew file mode 100644\n--- /dev/null\n+++ b/new\n@@ -0,0 +1 @@\n+new\n")
        self.update_export(out)
        result = combine(self.root, self.plan, 1)
        self.git("apply", "--check", result["patch"])

    def test_verified_patch_remains_available_while_cleanup_is_pending(self):
        self.save(1, "left", phase="cleanup-pending")
        self.save(2, "right")
        result = combine(self.root, self.plan, 2)
        self.assertTrue(result["ready"], result)
        self.assertEqual(result["cleanupPending"], [1])
        self.git("apply", "--check", result["patch"])

    def test_mixed_bases_are_rejected(self):
        self.save(1, "left")
        self.save(2, "right", base="e" * 40)
        with self.assertRaisesRegex(ValueError, "sources differ"):
            combine(self.root, self.plan, 2)
