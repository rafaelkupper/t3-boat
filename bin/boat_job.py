"""Manage one native T3 delegate in a disposable Boat VM."""

import fcntl
import hashlib
import ipaddress
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from boat_results import scratch_repository
from boat_capacity import RATES, _locked, check_limits
from boat_profile import (
    PROVIDERS, Profile, empty_workspace, named, panel_environment, panel_profile, valid_id,
)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BOAT = ("boat", "--no-update", "--org", "personal", "--json")
GUEST = "/home/user/.boat-t3.sh"
DONE = {"completed", "failed", "interrupted", "cancelled", "rolled_back"}


def command(*args, stdin=None, timeout=60, env=None):
    if args[0] == "git":
        env = boat_env()
    try:
        result = subprocess.run(
            args, input=stdin or b"", capture_output=True, timeout=timeout, env=env, check=False
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{args[0]} timed out") from None
    if result.returncode:
        reason = ""
        if args[0] == "boat":
            try:
                code = json.loads(result.stdout.splitlines()[-1]).get("code")
                if isinstance(code, str) and re.fullmatch("[a-z_]{1,60}", code):
                    reason = f" ({code})"
            except (IndexError, ValueError, AttributeError):
                pass
        raise RuntimeError(f"{args[0]} exited {result.returncode}{reason}")
    return result.stdout


def boat_env():
    return {
        key: os.environ[key]
        for key in ("PATH", "HOME", "TMPDIR", "XDG_CONFIG_HOME", "LANG", "TERM")
        if key in os.environ
    }


def boat(*args, timeout=60):
    try:
        raw = command(*BOAT, *args, timeout=timeout, env=boat_env())
        if args[0] in {"scp", "delete"}:
            return
        if args[0] == "new":
            return next(row for row in map(json.loads, raw.splitlines()) if row.get("event") == "ready")
        return json.loads(raw)
    except (ValueError, StopIteration, AttributeError):
        raise RuntimeError(f"boat {args[0]} returned an unexpected response") from None
    except RuntimeError as error:
        raise RuntimeError(f"boat {args[0]} failed. {error}") from None


def check_compute(ttl, size="small"):
    if size not in RATES:
        raise RuntimeError("Invalid Boat machine size.")
    check_limits(boat("limits", "--all"), size, 1, (ttl * RATES[size] + 99) // 100)


@dataclass
class Job:
    key: str
    profile: Profile
    ttl: int
    mode: str
    model: str | None
    base: str | None = None
    tree: str = "empty"
    sandbox: str | None = None
    expires: str | None = None
    environment: str | None = None
    address: str | None = None
    thread: str | None = None
    phase: str = "allocating"
    outcome: str | None = None
    size: str = "small"
    environment_id: str | None = None
    plan: str | None = None
    slot: int = 1
    effort: str | None = None
    repository: str | None = None
    patch_sha256: str | None = None
    runtime_mode: str = "approval-required"
    project_id: str | None = None
    exported_run: str | None = None
    agent_sha256: str | None = None

    @property
    def name(self):
        return "boat-t3-" + self.key

    def save(self, out, phase):
        self.phase = phase
        temporary = out / ".job.tmp"
        temporary.write_text(json.dumps(asdict(self), indent=2) + "\n")
        temporary.replace(out / "job.json")

    @classmethod
    def load(cls, out):
        data = json.loads((out / "job.json").read_bytes())
        if not re.fullmatch("[a-f0-9]{32}", data["key"]):
            raise RuntimeError("Invalid job key.")
        if data.get("address") is not None and not re.fullmatch(r"http://127\.0\.0\.1:\d+", data["address"]):
            raise RuntimeError("Invalid job tunnel address.")
        data["profile"] = Profile(**data["profile"])
        return cls(**data)

    def lookup(self):
        found = boat("list", "--all", "--label", f"t3-boat={self.key}")
        rows = found["sandboxes"]
        if found["pageInfo"]["hasMore"] is not False or len(rows) > 1:
            raise RuntimeError("Ambiguous sandbox ownership. Nothing was deleted.")
        if not rows:
            return None
        row = rows[0]
        if (
            row["labels"].get("t3-boat") != self.key
            or row["name"] != self.name
            or not re.fullmatch(r"bx_[a-z0-9]+", row["id"])
            or self.sandbox is not None
            and row["id"] != self.sandbox
        ):
            raise RuntimeError("Sandbox identity mismatch. Nothing was deleted.")
        return row["id"]

    def usage(self):
        usage = boat("ai", "usage", self.sandbox)
        if (
            usage["sandboxId"] != self.sandbox
            or usage["proxied"] is not True
            or usage["blocked"] is not False
            or usage["credentialProfileId"] != self.profile.id
        ):
            raise RuntimeError("Boat did not confirm the requested proxy profile on this VM.")
        if not isinstance(usage.get("usage"), list) or any(
            not isinstance(row, dict) or row.get("credential") not in PROVIDERS
            for row in usage["usage"]
        ):
            raise RuntimeError("Unexpected credential in Boat's per-VM usage report.")
        return usage

    def guest(self, action, *args, timeout=60, detach=False):
        options = ["--detach"] if detach else ["--timeout", str(timeout)]
        try:
            response = boat(
                "exec", self.sandbox, *options, "--", "bash", GUEST, action, *args, timeout=timeout + 30
            )
            if detach:
                if not response.get("processId"):
                    raise RuntimeError("No process id.")
                return
            if response["exitCode"] != 0 or response.get("stdoutTruncated"):
                raise RuntimeError("Command failed or output was truncated.")
            return response["stdout"]
        except RuntimeError as error:
            raise RuntimeError(f"Guest {action} failed. {error}") from None

    def upload(self, local, remote):
        boat("scp", str(local), f"{self.sandbox}:/home/user/{remote}", timeout=300)

    def verify_profile(self):
        expected = (self.profile.id, self.profile.credential)
        if panel_profile(boat, self.profile.provider) != expected or self.profile.version != panel_environment(
            boat, self.profile.name, self.environment_id, self.profile.id
        ):
            raise RuntimeError("The selected Boat subscription or environment changed.")

    def provision_environment(self, out):
        name = self.profile.name
        if any(row.get("name") == name for row in boat("env", "list")["environments"]):
            raise RuntimeError("The temporary environment name is already taken.")
        self.save(out, "creating-environment")
        created = boat("env", "new", name, "--safe-for-third-parties", "true")
        record = named(created["environments"], name, "environment")
        if not valid_id(record.get("id")):
            raise RuntimeError("Boat did not confirm the new environment ID.")
        self.environment_id = record["id"]
        self.save(out, "environment-created")
        env = named(boat("env", "list")["environments"], name, "environment")
        if (
            env["id"] != self.environment_id or env["proxyAiCredentials"] is not False
            or env["latestVersionNumber"] != 1 or not empty_workspace(env)
        ):
            raise RuntimeError("Expected a new, empty safe environment.")
        boat(
            "env", "set", name, "--safe-for-third-parties", "true",
            "--proxy-ai-credentials", "true", "--credential-profile", self.profile.id,
        )
        version = panel_environment(boat, name, self.environment_id, self.profile.id)
        self.profile = replace(self.profile, version=version)
        self.save(out, "environment-ready")

    def remove_environment(self):
        name = self.profile.name
        rows = boat("env", "list")["environments"]
        if not any(row["name"] == name or row["id"] == self.environment_id for row in rows):
            return
        env = named(rows, name, "environment")
        if (
            name != panel_name(self.profile.provider, self.key)
            or env["id"] != self.environment_id
            or not empty_workspace(env)
            or env["latestVersionNumber"] not in (1, 2)
            or (env["latestVersionNumber"] == 2 and env["credentialProfileId"] != self.profile.id)
        ):
            raise RuntimeError("Temporary environment identity changed. Cleanup stopped.")
        listing = boat("list", "--all")
        if listing["pageInfo"]["hasMore"] is not False or any(
            vm.get("environment") == name or vm.get("environmentId") == self.environment_id
            for vm in listing["sandboxes"]
        ):
            raise RuntimeError("Cannot confirm the temporary environment is unused.")
        boat("env", "rm", name)
        if any(
            row["name"] == name or row["id"] == self.environment_id
            for row in boat("env", "list")["environments"]
        ):
            raise RuntimeError("Boat still lists the temporary environment.")

    def create(self, out):
        self.provision_environment(out)
        check_compute(self.ttl, self.size)
        self.save(out, "allocating")

        args = [
            "new",
            "--personal",
            "--type",
            self.size,
            "--environment",
            self.profile.name,
            "--name",
            self.name,
            "--label",
            f"t3-boat={self.key}",
            "--ttl",
            str(self.ttl),
            "--no-snapshots",
            "--no-monitoring",
            "--inbound",
            "boat-only",
            "--allow-from",
            "me",
        ]
        ready = boat(*args, timeout=240)
        self.sandbox = ready["id"]
        if self.lookup() != self.sandbox:
            raise RuntimeError("Could not verify the created sandbox.")
        self.save(out, "provisioning")
        vm = boat("info", self.sandbox)["sandbox"]
        network = boat("network", "get", self.sandbox)["network"]
        allowed = network["inboundAllow"]
        if (
            vm["id"] != self.sandbox
            or vm["environment"] != self.profile.name
            or vm["type"] != self.size
            or network["inbound"] != "boat-only"
            or len(allowed) != 1
            or ipaddress.ip_network(allowed[0]).num_addresses != 1
            or vm["environmentVersion"] != self.profile.version
            or vm["snapshots"] is not False
            or vm["monitoring"] is not False
            or vm["network"]["inbound"] != "boat-only"
            or vm["ttlSeconds"] != self.ttl
            or not vm["archiveAfter"]
        ):
            raise RuntimeError("The VM does not match the checked environment or lifetime.")
        self.expires = vm["archiveAfter"]
        now = datetime.now(UTC)
        if not now < datetime.fromisoformat(self.expires) <= now + timedelta(seconds=self.ttl + 60):
            raise RuntimeError("Unexpected Boat auto-stop deadline.")
        self.verify_profile()
        self.usage()
        self.save(out, "verified")

    def prepare(self, source):
        self.upload(ROOT / "files/boat-t3.sh", ".boat-t3.sh")
        extra = []
        if self.agent_sha256:
            self.upload(source.with_name("agents.tar.gz"), ".boat-agents.tar.gz")
            extra.append(self.agent_sha256)
        if source.exists():
            self.upload(source, ".boat-source.tar")
        tree, version = (
            self.guest("prepare", self.tree, self.name, *extra, timeout=300)
            .strip()
            .splitlines()
        )
        if (self.tree != "empty" and tree != self.tree) or not re.fullmatch("[0-9a-f]{40}", tree):
            raise RuntimeError("The guest source tree differs from the working snapshot.")
        self.tree = tree
        self.guest("serve", detach=True)
        if json.loads(self.guest("project", timeout=120)) != []:
            raise RuntimeError("Expected a fresh T3 project.")
        print(f"{version} ready on {self.name}, expires {self.expires}", file=sys.stderr, flush=True)

    def current(self):
        threads = json.loads(self.guest("list"))
        if not isinstance(threads, list):
            raise TypeError("Invalid T3 thread list.")
        if not threads:
            return None
        if self.thread:
            threads = [item for item in threads if item["threadId"] == self.thread]
        elif len(threads) > 1:
            threads = [item for item in threads if not item.get("parentThreadId")]

        if len(threads) != 1 or self.thread and threads[0]["threadId"] != self.thread:
            raise RuntimeError("Expected exactly one T3 thread in this workspace.")
        return threads[0]

    @staticmethod
    def settled(thread):
        return (
            thread["status"] in DONE
            and not thread.get("waitingForInput")
            and not thread.get("pendingBackgroundTasks")
        )

    def export(self, out, thread):
        self.save(out, "exporting")
        checks = self.guest("export", self.thread, self.tree)
        with tempfile.TemporaryDirectory(dir=out) as scratch:
            stage = Path(scratch)
            for name in ("thread.json", "model.json", "changes.patch"):
                path = stage / name
                boat("scp", f"{self.sandbox}:/home/user/.boat-t3/{name}", str(path), timeout=180)
                with path.open("rb") as handle:
                    digest = hashlib.file_digest(handle, "sha256").hexdigest()
                if f"{digest}  {name}" not in checks.splitlines():
                    raise RuntimeError(f"Transfer verification failed for {name}.")
                if name == "changes.patch":
                    self.patch_sha256 = digest
            result = json.loads((stage / "thread.json").read_bytes())
            selected = json.loads((stage / "model.json").read_bytes())
            final = result["thread"]
            usage = self.usage()
            current = self.current()
            if (
                not current
                or current["status"] != thread["status"]
                or current["latestRunId"] != thread["latestRunId"]
                or current.get("waitingForInput")
                or current.get("pendingBackgroundTasks")
                or final["threadId"] != self.thread
                or final["status"] != thread["status"]
                or final["latestRunId"] != thread["latestRunId"]
                or final["pendingRequestCount"]
                or final["activeRunId"]
                or final["worktreePath"] is not None
            ):
                raise RuntimeError("T3 changed during collection or used a separate worktree.")
            for path in stage.iterdir():
                path.replace(out / path.name)
        (out / "usage.json").write_text(json.dumps(usage, indent=2) + "\n")
        self.outcome = "unverified"
        self.save(out, "captured")
        # A native T3 thread can switch both model and subscription between turns.
        provider = selected["instanceId"]
        if (
            provider not in PROVIDERS.values()
            or final["providerInstanceId"] != provider
            or final["interactionMode"] != "default"
            or final["runtimeMode"] != self.runtime_mode
            or selected["model"] != final["model"]
        ):
            raise RuntimeError("The exported thread used an unexpected provider, model or mode.")
        if final["status"] != "completed" or result.get("error"):
            raise RuntimeError("T3 did not complete the turn. See the saved thread.json.")
        replies = [
            m["text"]
            for m in result["messages"]
            if m["role"] == "assistant" and m["runId"] == final["latestRunId"] and m["text"].strip()
        ]
        if not replies:
            raise RuntimeError("The final run did not return an answer.")
        credential = next(key for key, value in PROVIDERS.items() if value == provider)
        if not any(
            row["credential"] == credential
            and row["model"] == final["model"]
            and row["requests"] > row["errors"]
            for row in usage["usage"]
        ):
            raise RuntimeError("Result saved. Boat did not confirm a successful proxied model call.")
        self.outcome = "completed"
        self.exported_run = final["latestRunId"]
        self.save(out, "captured")
        return replies[-1]

    def links(self):
        links = json.loads(command("t3", "environment", "list", "--json"))
        return [
            link
            for link in links
            if link["label"] == self.name and self.address in [url.rstrip("/") for url in link["urls"]]
        ]

    def unlink(self):
        if self.address:
            links = self.links()
            if len(links) > 1:
                raise RuntimeError("Ambiguous T3 environment. Refusing to unlink.")
            for link in links:
                if self.environment and self.environment != link["environmentId"]:
                    raise RuntimeError("T3 environment identity changed. Refusing to unlink.")
                command("t3", "environment", "unlink", link["environmentId"])
            if self.links():
                raise RuntimeError("The temporary T3 link is still present.")
            self.address = None

    @contextmanager
    def tunnel(self, port=0):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", port))
            port = sock.getsockname()[1]
        with subprocess.Popen(
            [*BOAT, "forward", self.sandbox, "--remote", "3773", "--local", str(port), "--bind", "127.0.0.1"],
            env=boat_env(),
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as tunnel:
            try:
                for _ in range(100):
                    if tunnel.poll() is not None:
                        raise RuntimeError("boat forward stopped before pairing.")
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=1):
                            break
                    except OSError:
                        time.sleep(0.2)
                else:
                    raise RuntimeError("boat forward did not become ready.")
                yield tunnel, f"http://127.0.0.1:{port}"
            finally:
                try:
                    os.killpg(tunnel.pid, signal.SIGTERM)
                    tunnel.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(tunnel.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def close(self, out):
        if not self.environment_id and self.phase in {"creating-environment", "cleanup-pending"}:
            # A lost creation reply cannot establish ownership from a name alone.
            self.save(out, "cleanup-pending")
            if any(row["name"] == self.profile.name for row in boat("env", "list")["environments"]):
                raise RuntimeError("Unconfirmed environment identity. Check the Boat environment before cleanup.")
        self.save(out, "cleanup-pending")
        try:
            self.unlink()
        finally:
            sandbox = self.lookup()
            if sandbox:
                self.sandbox = sandbox
                boat("delete", sandbox, "--yes", timeout=180)
                if self.lookup():
                    raise RuntimeError("Boat still lists this sandbox.")
        if self.environment_id:
            self.remove_environment()
        self.save(out, "closed")
        print("Boat no longer lists the sandbox.", file=sys.stderr)


def selected_tree(git, entries):
    git("read-tree", "--empty")
    git("update-index", "-z", "--index-info", data=entries)
    return git("write-tree").decode().strip()


def capture_files(repo, store, paths):
    """Read the working files into a private index without modifying the source."""
    git = scratch_repository(store, None, None)
    (store / "info/attributes").write_text("* -text -ident -eol -filter -working-tree-encoding\n")
    work = ("--work-tree", repo, "--literal-pathspecs")
    listing = ("ls-files", "-z", "--others", "--exclude-standard", "--", *(paths or []))
    in_git = any((directory / ".git").exists() for directory in (repo, *repo.parents))
    if in_git:
        # Let the source Git index supply tracked files and the project's ignore rules.
        files = command("git", "--no-optional-locks", "-C", repo, "--literal-pathspecs",
                        "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *(paths or []))
    else:
        files = git(*work, *listing)
    # Include individually named inputs even when ignored, such as generated images.
    chosen = {os.fsencode(p) for p in paths or [] if (repo / p).is_file() or (repo / p).is_symlink()}
    names = []
    for raw in set(files.split(b"\0")) | chosen:
        if not raw:
            continue
        name = Path(os.fsdecode(raw))
        if name.name in {".env", ".npmrc", ".netrc", "id_rsa", "id_ed25519"} or name.name.startswith(".env."):
            continue
        if raw.endswith(b"/") or (repo / name).is_dir() and not (repo / name).is_symlink():
            continue
        names.append(raw + b"\0")
    git(*work, "update-index", "--add", "--remove", "-z", "--stdin", data=b"".join(names))
    base = git("write-tree").decode().strip()
    git("update-ref", "refs/boat/base", base)
    (store / "source").write_text(str(repo))
    return base


def snapshot(repo, target, job, paths=None, *, store=None, all_paths=None):
    repo = repo.resolve(strict=True)
    for selection in (paths, all_paths):
        if selection is not None and (
            not selection or any(not p or p.startswith("/") or set(p.split("/")) & {"", ".", "..", ".git"}
                                 for p in selection)
        ):
            raise RuntimeError("Expected literal project-relative paths.")
    job.repository = str(repo)
    try:
        with tempfile.TemporaryDirectory() as temp:
            if store is None:
                store = Path(temp) / "files"
                store.mkdir()
                job.base = capture_files(repo, store, all_paths if all_paths is not None else paths)
            else:
                # Publish once per wave. Concurrent children use the same input bytes.
                store.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with _locked(store.parent):
                    if not store.exists():
                        with tempfile.TemporaryDirectory(dir=store.parent) as staging:
                            staged = Path(staging) / "files"
                            staged.mkdir(mode=0o700)
                            capture_files(repo, staged, all_paths)
                            staged.rename(store)
                if (store / "source").read_text() != str(repo):
                    raise RuntimeError("Boat package source folder changed.")
                job.base = command("git", "-C", store, "rev-parse", "refs/boat/base").decode().strip()
            tmp = Path(temp) / "archive"
            tmp.mkdir()
            git = scratch_repository(tmp, store, job.base)
            # This is a workspace transfer. Release archive rules must not drop or rewrite inputs.
            (tmp / "info/attributes").write_text(
                "* -text -ident -eol -filter -working-tree-encoding -export-ignore -export-subst\n"
            )
            entries = git("--literal-pathspecs", "ls-tree", "-rz", job.base, "--", *(paths or []))
            names = {os.fsdecode(row.split(b"\t", 1)[1]) for row in entries.split(b"\0") if row}
            for path in paths or []:
                if path not in names and not any(name.startswith(path + "/") for name in names):
                    raise RuntimeError(f"Missing package path: {path}")
            job.tree = selected_tree(git, entries) if paths else job.base
            git("archive", "--format=tar", "--output", target.resolve(), job.tree)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        raise RuntimeError("Could not snapshot the selected working files.") from None
    with tarfile.open(target, "r:") as archive:
        if {item.name for item in archive if not item.isdir()} != names:
            raise RuntimeError("The workspace archive is incomplete.")


def panel_name(provider, key):
    return ("t3-claude-" if provider == "claudeAgent" else "t3-codex-") + key[:24]


@contextmanager
def control(out):
    descriptor = os.open(out, os.O_RDONLY)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("A controller is active. Use boat_finish to request cancellation.") from None
        yield
    finally:
        os.close(descriptor)
