#!/usr/bin/python3 -I
"""Reapply the local web changes to the running T3 release. Never update or restart T3."""
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

HOME = Path.home()
STATE = HOME / ".local/state/t3-boat/frontend"
LABEL = "local.t3-boat.frontend"
PLIST = HOME / "Library/LaunchAgents" / (LABEL + ".plist")
LOG = HOME / "Library/Logs/T3Code/t3-boat.log"
RUNTIME = HOME / ".t3/runtime"
REPO = "https://github.com/pingdotgg/t3code.git"
FILES = ("frontend-update.py", "custom-frontend.sh", "swap-frontend.py")
DOMAIN = f"gui/{os.getuid()}"


def run(*args, cwd=None, capture=False, timeout=600):
    return subprocess.run(args, cwd=cwd, check=True, timeout=timeout,
                          stdout=subprocess.PIPE if capture else None).stdout


def export(source, dest):
    patch = (source / "patches/boat.patch").read_bytes()
    if not patch:
        raise RuntimeError("No local web changes to install.")
    for file in FILES:
        temp = dest / (file + ".tmp")
        shutil.copy2(source / "scripts" / file, temp)
        temp.replace(dest / file)
    write(dest / "frontend.patch", patch)


def write(path, contents):
    temp = path.with_suffix(".tmp")
    temp.write_bytes(contents)
    temp.replace(path)


def active():
    port = json.loads((HOME / ".t3/userdata/server-runtime.json").read_text())["port"]
    if not isinstance(port, int) or not 0 < port < 65536:
        raise RuntimeError("Invalid T3 port.")
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/.well-known/t3/environment", timeout=5) as r:
        version = json.load(r)["serverVersion"]
    if not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+(?:-[a-zA-Z0-9.-]+)?", version):
        raise RuntimeError("Invalid T3 version.")
    return RUNTIME / "versions" / version


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(state, runtime, live):
    version = run(runtime / "t3", "--version", capture=True).decode().strip().removeprefix("t3 v")
    if live and version != runtime.name:
        raise RuntimeError("Installed and serving versions differ.")
    tag = "v" + version
    print(datetime.datetime.now().isoformat(), "Preparing", tag, flush=True)
    with tempfile.TemporaryDirectory(prefix="t3-frontend-") as tmp:
        root = Path(tmp)
        def cmd(*args):
            run(*args, cwd=root)
        cmd("git", "init", "-q")
        cmd("git", "fetch", "--depth=1", "--no-tags", REPO, f"refs/tags/{tag}:refs/tags/{tag}")
        cmd("git", "checkout", "-q", "--detach", tag)
        cmd("git", "apply", "--index", state / "frontend.patch")
        paths = run("git", "diff", "--cached", "--name-only", "-z", "--", "*.ts", "*.tsx",
                    cwd=root, capture=True).decode().rstrip("\0").split("\0")
        cmd("pnpm", "install", "--frozen-lockfile", "--prefer-offline", "--reporter=append-only")
        vp = root / "node_modules/.bin/vp"
        cmd(vp, "run", "check", *paths)
        tests = [str(Path(p).relative_to("apps/web")) for p in paths if ".test." in p and ".browser." not in p]
        run(vp, "test", "run", *tests, cwd=root / "apps/web")
        for file in FILES[1:]:
            shutil.copy2(state / file, root / "scripts" / file)
        if live and active() != runtime:
            raise RuntimeError("T3 changed versions during the build.")
        os.environ["T3_RUNTIME_DIR"] = str(runtime)
        cmd("scripts/custom-frontend.sh", "install")


def sync(state, runtime, *, live, automatic=False):
    index = runtime / "client/index.html"
    stamp = state / "installed.json"
    key = [runtime.name, digest(state / "frontend.patch")]
    if stamp.exists() and json.loads(stamp.read_text()) == [*key, digest(index)]:
        return
    attempt = state / "last-attempt"
    if automatic and attempt.exists() and attempt.read_text() == str(key) and time.time() - attempt.stat().st_mtime < 3600:
        return
    attempt.write_text(str(key))
    build(state, runtime, live)
    write(stamp, json.dumps([*key, digest(index)]).encode())
    attempt.unlink()
    print(datetime.datetime.now().isoformat(), "Installed", runtime.name, flush=True)


def enable():
    LOG.parent.mkdir(parents=True, exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_bytes(plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": ["/usr/bin/python3", "-I", str(STATE / FILES[0]), "auto"],
        "WatchPaths": [str(RUNTIME / "service-state.json")],
        "EnvironmentVariables": {"PATH": os.environ["PATH"]},
        "RunAtLoad": True,
        "StartInterval": 300,
        "ProcessType": "Background",
        "StandardOutPath": str(LOG), "StandardErrorPath": str(LOG),
    }))
    if subprocess.run(["launchctl", "print", DOMAIN + "/" + LABEL], capture_output=True).returncode:
        run("launchctl", "bootstrap", DOMAIN, PLIST)


def main():
    os.umask(0o077)
    os.environ.update(CI="1", GIT_TERMINAL_PROMPT="0")
    if sys.platform != "darwin":
        sys.exit("The automatic web installer requires macOS.")
    action = sys.argv[1] if len(sys.argv) == 2 else ""
    if action not in ("enable", "sync", "auto", "restore", "rehearse"):
        sys.exit("Use enable, sync, restore or rehearse (with a disposable T3_RUNTIME_DIR).")
    source = Path(__file__).resolve().parents[1]
    if action == "rehearse":
        target = Path(os.environ["T3_RUNTIME_DIR"]).resolve()
        if target.is_relative_to(RUNTIME.resolve()):
            sys.exit("Rehearsals need a disposable runtime copy.")
        with tempfile.TemporaryDirectory() as tmp:
            export(source, Path(tmp))
            sync(Path(tmp), target, live=False)
        return
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        paused = STATE / "paused"
        if action == "restore":
            runtime = active()
            paused.touch()
            os.environ["T3_RUNTIME_DIR"] = str(runtime)
            run(source / "scripts/custom-frontend.sh", "restore")
            return
        if action == "auto" and paused.exists():
            return
        if action != "auto":
            export(source, STATE)
            paused.unlink(missing_ok=True)
        sync(STATE, active(), live=True, automatic=action == "auto")
    if action == "enable":
        enable()


if __name__ == "__main__":
    main()
