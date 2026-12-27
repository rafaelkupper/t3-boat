"""Exercise source transfer and the guest bootstrap without network access."""
import hashlib
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_boat_panel import ROOT
with patch.object(sys, "path", [str(ROOT / "bin"), *sys.path]):
    import boat_job

T3_STUB = """#!/bin/sh
case "$1 $2" in
  'thread start') echo --option ;;
  'thread show'|'thread configure') echo '{}' ;;
  'environment name'|'project add'|'serve --help') exit 0 ;;
  '--version ') echo t3-test ;;
  *) exit 1 ;;
esac
"""


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_package_uses_committed_bytes_without_running_checkout_filters(self):
        source = self.root / "repo"
        source.mkdir()

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=source)

        git("init", "-q")
        (source / ".gitattributes").write_text("selected filter=fixture\n")
        (source / "selected").write_text("committed\n")
        (source / "other").touch()
        git("add", ".")
        git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
        git("config", "core.autocrlf", "true")
        git("config", "filter.fixture.smudge", "tr a-z A-Z")
        job = boat_job.Job("a" * 32, None, 86_400, "fleet", None)
        target = self.root / "source.tar"
        objects = git("count-objects")
        boat_job.snapshot(source, target, job, ["selected", ".gitattributes"])
        self.assertEqual(git("count-objects"), objects)
        with tarfile.open(target) as archive:
            self.assertEqual(archive.extractfile("selected").read(), b"committed\n")

    def test_current_working_files_and_literal_paths(self):
        source = self.root / "repo"
        source.mkdir()

        def git(*args):
            subprocess.run(["git", *args], cwd=source, capture_output=True, check=True)

        git("init", "-q", "-b", "main")
        (source / "sub").mkdir()
        (source / "sub/committed").write_text("content")
        (source / ".gitignore").write_text("private\n")
        (source / "private").write_text("not uploaded")
        git("add", ".")
        git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "test")
        job = boat_job.Job("a" * 32, None, 1800, "fleet", None)
        target = self.root / "source.tar"
        boat_job.snapshot(source / "sub", target, job)
        with tarfile.open(target) as archive:
            self.assertEqual(archive.getnames(), ["committed"])
        boat_job.snapshot(source, target, job)
        with tarfile.open(target) as archive:
            self.assertEqual(archive.getnames(), [".gitignore", "sub", "sub/committed"])
        base = job.base
        for invalid in ([], ["/sub"], ["../sub"], ["sub", "missing"], ["*"]):
            with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                boat_job.snapshot(source, target, job, invalid)
        boat_job.snapshot(source, target, job, ["sub"])
        with tarfile.open(target) as archive:
            self.assertEqual(archive.getnames(), ["sub", "sub/committed"])
        self.assertNotEqual(job.base, base)
        git("diff", "--cached", "--exit-code")
        (source / ".gitattributes").write_text("sub/committed export-ignore\n")
        (source / "item*").write_text("literal")
        (source / "item2").write_text("not selected")
        git("add", ".")
        git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "attributes")
        for selection in (None, ["sub"], ["sub/committed", ".gitattributes"]):
            with self.subTest(selection=selection):
                boat_job.snapshot(source, target, job, selection)
                with tarfile.open(target) as archive:
                    self.assertEqual(archive.extractfile("sub/committed").read(), b"content")
        boat_job.snapshot(source, target, job, ["private"])
        with tarfile.open(target) as archive:
            self.assertEqual(archive.getnames(), ["private"])
        boat_job.snapshot(source, target, job, ["item*"])
        with tarfile.open(target) as archive:
            self.assertEqual(archive.getnames(), ["item*"])
        (source / "untracked").touch()
        (source / ".gitattributes").unlink()
        (source / "sub/committed").write_text("staged")
        git("add", "sub/committed")
        (source / "sub/committed").write_text("local")
        (source / ".env").write_text("excluded")
        index = (source / ".git/index").read_bytes()
        boat_job.snapshot(source, target, job)
        self.assertEqual(index, (source / ".git/index").read_bytes())
        with tarfile.open(target) as archive:
            self.assertIn("untracked", archive.getnames())
            self.assertNotIn(".env", archive.getnames())
            self.assertNotIn(".gitattributes", archive.getnames())
            self.assertNotIn("private", archive.getnames())
            self.assertEqual(archive.extractfile("sub/committed").read(), b"local")

    def test_non_git_wave_freezes_common_files_once_and_sends_only_selected_paths(self):
        folder = self.root / "references"
        folder.mkdir()
        (folder / ".gitignore").write_text("ignored\n")
        for name in ("left", "right", "ignored"):
            (folder / name).write_text("original")
        target = self.root / "source.tar"
        store = self.root / "sources" / ("b" * 64)
        job = boat_job.Job("a" * 32, None, 86400, "fleet", None)
        for slot in ("left", "right"):
            boat_job.snapshot(folder, target, job, [slot], store=store, all_paths=["left", "right"])
            with tarfile.open(target) as archive:
                self.assertEqual(archive.getnames(), [slot])
                self.assertEqual(archive.extractfile(slot).read(), b"original")
            (folder / "right").write_text("later")
        boat_job.snapshot(folder, target, job)
        with tarfile.open(target) as archive:
            self.assertNotIn("ignored", archive.getnames())
            self.assertEqual(archive.extractfile("right").read(), b"later")
        self.assertFalse((folder / ".git").exists())

    def test_nightly_discovery_only_retries_github_quota_errors(self):
        quota = "GET https://api.github.com/repos/pingdotgg/t3code/releases?per_page=100&page=1 returned HTTP "
        for index, (failure, tag, success) in enumerate((
            (quota + "403", "1.2.3-nightly.20300101.1234", True),
            (quota + "429", "2.0.1-nightly.20300102.44", True),
            (quota + "403", "invalid", False),
            ("t3 install: checksum mismatch", None, False),
            ("GET https://github.com/example/archive returned HTTP 403", None, False),
        )):
            with self.subTest(failure=failure, tag=tag):
                home = self.root / str(index)
                tools = home / ".local/bin"
                tools.mkdir(parents=True)
                (home / "initial-error").write_text(failure + "\n")
                (home / "tags").write_text(json.dumps({"latest": "1.0.0", "nightly": tag}))
                (home / "install").write_text("""#!/bin/sh
set -eu
if [ -z "${T3CODE_VERSION:-}" ]; then cat "$HOME/initial-error"; exit 1; fi
echo "$T3CODE_CHANNEL $T3CODE_VERSION" >"$HOME/resolved"
cp "$HOME/fake-t3" "$HOME/.local/bin/t3"
chmod +x "$HOME/.local/bin/t3"
""")
                (home / "fake-t3").write_text(T3_STUB)
                curl = tools / "curl"
                curl.write_text("""#!/bin/sh
set -eu
case "$6" in
  https://t3.codes/install.sh) cp "$HOME/install" "$8" ;;
  https://registry.npmjs.org/-/package/t3/dist-tags) touch "$HOME/lookup"; cat "$HOME/tags" ;;
  *) exit 1 ;;
esac
""")
                curl.chmod(0o700)
                result = subprocess.run(
                    ["bash", ROOT / "files/boat-t3.sh", "prepare", "empty", "guest"],
                    env={"HOME": str(home), "PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1"},
                    cwd=home, capture_output=True, timeout=15,
                )
                self.assertEqual(result.returncode, 0 if success else 25, result.stderr)
                self.assertEqual((home / "lookup").exists(), tag is not None)
                self.assertEqual((home / "resolved").exists(), success)
                if success:
                    self.assertEqual((home / "resolved").read_text().strip(), f"nightly {tag}")
                    self.assertEqual(result.stdout.splitlines()[-1], b"t3-test")

    def test_guest_exports_a_patch_from_the_original_tree_without_touching_the_index(self):
        home = self.root / "home"
        tools = home / ".local/bin"
        tools.mkdir(parents=True)
        t3 = tools / "t3"
        t3.write_text(T3_STUB)
        t3.chmod(0o700)
        env = {"HOME": str(home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "GIT_CONFIG_NOSYSTEM": "1"}

        def run(*args):
            return subprocess.run(args, cwd=home, env=env, check=True, capture_output=True).stdout

        script = ("bash", ROOT / "files/boat-t3.sh")
        tree, version = run(*script, "prepare", "empty", "guest").decode().splitlines()
        self.assertEqual(version, "t3-test")
        work = home / "t3-workspace"
        git = ("git", "-C", work)
        (work / "old").write_text("remove this")
        (work / ".gitignore").write_text("private\n")
        run(*git, "add", ".")
        run(*git, "commit", "-qm", "base")
        tree = run(*git, "rev-parse", "HEAD^{tree}").decode().strip()
        target = home / "clean"
        run("git", "clone", "--quiet", work, target)
        (work / "old").unlink()
        (work / "new").write_bytes(b"binary\0change")
        run(*git, "add", "-A")
        run(*git, "commit", "-qm", "update")
        (work / "private").write_text("untracked secret")
        (work / "late").write_text("after commit")
        before = (work / ".git/index").read_bytes()
        checks = run(*script, "export", "thread", tree).decode()
        self.assertEqual((work / ".git/index").read_bytes(), before)
        delta = home / ".boat-t3/changes.patch"
        self.assertIn(hashlib.sha256(delta.read_bytes()).hexdigest() + "  changes.patch", checks)
        run("git", "-C", target, "apply", delta)
        self.assertEqual((target / "new").read_bytes(), b"binary\0change")
        self.assertEqual((target / "late").read_text(), "after commit")
        self.assertFalse((target / "private").exists())
        self.assertFalse((target / "old").exists())
