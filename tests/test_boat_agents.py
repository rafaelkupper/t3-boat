"""Real guest bootstrap, independent worker streams and no hosted compute."""
import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT / "bin"), *sys.path]):
    import boat_agents
    import boat_fleet as fleet


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.base / "guest"
        self.home.mkdir()
        self.config = self.base / "config"
        self.skill = self.config / "skills/sample"
        self.skill.mkdir(parents=True)
        (self.config / "AGENTS.md").write_text("codex")
        (self.config / "CLAUDE.md").write_text("claude")
        (self.skill / "SKILL.md").write_text("sample")
        tool = self.skill / "run"
        tool.write_text("#!/bin/sh\necho loaded\n")
        tool.chmod(0o755)
        self.enterContext(patch.dict(os.environ, T3_BOAT_AGENT_CONFIG=str(self.config)))
        stub = self.home / ".local/bin/t3"
        stub.parent.mkdir(parents=True)
        stub.write_text("""#!/bin/sh
set -eu
test -s "$HOME/.codex/AGENTS.md"
test -s "$HOME/.claude/CLAUDE.md"
test -f "$HOME/.agents/skills/sample/SKILL.md"
test -x "$HOME/.claude/skills/sample/run"
case "$1 ${2:-}" in
  'thread start') echo --option ;;
  'thread list') echo '[]' ;;
  'thread show'|'thread configure') echo '{}' ;;
  '--version ') echo 't3-fixture' ;;
esac
""")
        stub.chmod(0o700)
        (stub.parent / "python3").symlink_to(sys.executable)
        self.env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "GIT_CONFIG_NOSYSTEM": "1"}
        self.script = ROOT / "files/boat-t3.sh"

    def guest(self, *args):
        return subprocess.check_output(["bash", self.script, *args], cwd=self.home, env=self.env,
                                       stderr=subprocess.PIPE, timeout=15).decode()

    def test_configured_prepare_preserves_project_and_auth(self):
        source = self.base / "source.tar"
        project = self.base / "project"
        project.mkdir()
        (project / "AGENTS.md").write_text("project")
        (project / "CLAUDE.md").write_text("local")
        job = fleet.Job("a"*32, None, 86400, "fleet", "example")
        fleet.snapshot(project, source, job)
        original = job.tree
        auth = self.home / ".codex/auth.json"
        auth.parent.mkdir()
        auth.write_text("guest-owned")
        archive = boat_agents.snapshot()
        job.agent_sha256 = hashlib.sha256(archive).hexdigest()
        (self.base / "agents.tar.gz").write_bytes(archive)
        job.upload = lambda path, name: shutil.copyfile(path, self.home / name)
        job.guest = lambda *args, **kw: self.guest(*args) if args[0] != "serve" else None
        job.prepare(source)
        self.assertEqual(job.tree, original)
        self.assertEqual(auth.read_text(), "guest-owned")
        self.assertEqual((self.home / ".codex/AGENTS.md").read_text(), "codex")
        self.assertEqual((self.home / ".claude/CLAUDE.md").read_text(), "claude")
        for folder in (".agents", ".claude"):
            skill = self.home / folder / "skills/sample"
            self.assertEqual((skill / "SKILL.md").read_text(), "sample")
            self.assertEqual(subprocess.check_output([skill / "run"]), b"loaded\n")
        self.assertFalse((self.home / ".boat-agents.tar.gz").exists())
        self.guest("export", "thread", original)
        self.assertEqual((self.home / ".boat-t3/changes.patch").read_bytes(), b"")
        work = self.home / "t3-workspace"
        self.assertEqual((work / "AGENTS.md").read_text(), "project")
        self.assertEqual((work / "CLAUDE.md").read_text(), "local")

    def test_invalid_digest_stops_before_t3(self):
        (self.home / ".boat-agents.tar.gz").write_bytes(boat_agents.snapshot())
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            self.guest("prepare", "empty", "test", "0"*64)
        self.assertEqual(failure.exception.returncode, 27)
        self.assertFalse((self.home / ".codex/AGENTS.md").exists())

    def test_conflicting_instructions_are_preserved(self):
        agents = self.home / ".codex/AGENTS.md"
        agents.parent.mkdir()
        agents.write_text("existing")
        data = boat_agents.snapshot()
        (self.home / ".boat-agents.tar.gz").write_bytes(data)
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            self.guest("prepare", "empty", "test", hashlib.sha256(data).hexdigest())
        self.assertEqual(failure.exception.returncode, 26)
        self.assertEqual(agents.read_text(), "existing")

    def test_one_frozen_snapshot_for_all_slots_and_no_snapshot_on_status(self):
        data = {"packages": [{}, {}]}
        initial = boat_agents.snapshot()
        plan = "a"*64
        streams = []
        def launch(argv, stdin, **opts):
            streams.append(os.fdopen(os.dup(stdin.fileno()), "rb"))
            self.addCleanup(streams[-1].close)
            self.assertEqual(argv[-1], hashlib.sha256(initial).hexdigest())
            (self.skill / "SKILL.md").write_text("updated")
        with (patch.object(fleet, "JOBS", self.base / "jobs"),
              patch.object(fleet.subprocess, "Popen", side_effect=launch),
              patch.object(boat_agents, "snapshot", return_value=initial) as snapshot):
            fleet.handle("start", plan, data, {})
            fleet.handle("status", plan, data, {})
            snapshot.assert_called_once()
        self.assertEqual([s.read() for s in streams], [initial, initial])

    def test_partial_start_cannot_change_package_within_a_plan(self):
        data = {"packages": [{}, {}]}
        plan = "b"*64
        with (patch.object(fleet, "JOBS", self.base / "jobs"),
              patch.object(fleet, "spawn") as spawn,
              patch.object(boat_agents, "snapshot", side_effect=[b"original", b"changed", b"original"])):
            fleet.handle("start", plan, data, {"slots": [1]})
            with self.assertRaisesRegex(ValueError, "changed"):
                fleet.handle("start", plan, data, {"slots": [2]})
            self.assertFalse(fleet.receipt(plan, 2).exists())
            fleet.handle("start", plan, data, {"slots": [2]})
            self.assertEqual(spawn.call_count, 2)

    def test_bad_package_stops_entire_batch_before_allocation(self):
        with (patch.object(boat_agents, "snapshot", side_effect=ValueError("invalid")),
              patch.object(fleet, "spawn") as spawn, self.assertRaises(ValueError)):
            fleet.handle("start", "a"*64, {"packages": [{}, {}]}, {})
        spawn.assert_not_called()

    def test_disabled_by_default_and_only_sends_selected_files(self):
        del os.environ["T3_BOAT_AGENT_CONFIG"]
        self.assertIsNone(boat_agents.snapshot())
        os.environ["T3_BOAT_AGENT_CONFIG"] = str(self.config)
        (self.skill / ".DS_Store").touch()
        (self.skill / "agents").mkdir()
        (self.skill / "agents/openai.yaml").write_text("policy: {}")
        with tarfile.open(fileobj=io.BytesIO(boat_agents.snapshot())) as archive:
            self.assertEqual(set(archive.getnames()), {
                "AGENTS.md", "CLAUDE.md", "skills/sample/SKILL.md", "skills/sample/run",
                "skills/sample/agents/openai.yaml"})
            self.assertTrue(all(f.isfile() and f.mode in (0o600, 0o700) for f in archive))

    def test_reject_links_special_files_and_profile_content(self):
        secret = self.base / "outside"
        secret.write_text("excluded")
        for name in ("auth.json", ".env", "x.pem", ".git", ".ssh", "bad\\file"):
            path = self.skill / name
            path.touch()
            with self.subTest(name=name), self.assertRaises(ValueError):
                boat_agents.snapshot()
            path.unlink()
        path = self.skill / "outside"
        for create in (lambda: path.symlink_to(secret), lambda: path.symlink_to(self.base),
                       lambda: os.link(secret, path), lambda: os.mkfifo(path)):
            create()
            with self.assertRaises(ValueError):
                boat_agents.snapshot()
            path.unlink()
        (self.config / "settings.json").touch()
        with self.assertRaises(ValueError):
            boat_agents.snapshot()
        (self.config / "settings.json").unlink()
        (self.skill / "SKILL.md").unlink()
        with self.assertRaises(ValueError):
            boat_agents.snapshot()
