"""Assemble verified package changes with a disposable Git index."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from boat_capacity import MAX_SLOTS

EXPORTED = {"captured", "cleanup-pending", "closed"}


def scratch_repository(tmp, repo, base):
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp), "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*args, data=None):
        return subprocess.check_output(["git", *args], cwd=tmp, env=env, input=data,
                                       stderr=subprocess.PIPE, timeout=60)

    git("init", "--bare", "-q")
    if (repo is None) != (base is None):
        raise ValueError("Inconsistent package source.")
    if repo is not None:
        if not re.fullmatch("[0-9a-f]{40}", base):
            raise ValueError("Invalid Git base.")
        objects = git("-C", repo, "rev-parse", "--path-format=absolute", "--git-path", "objects")
        (tmp / "objects/info/alternates").write_bytes(objects)
        git("read-tree", base)
    else:
        git("read-tree", "--empty")
    return git


def combine(state, plan, count):
    if not re.fullmatch("[0-9a-f]{64}", plan) or not 1 <= count <= MAX_SLOTS:
        raise ValueError("Invalid plan.")
    packages = [{"slot": i, "phase": "missing"} for i in range(1, count + 1)]
    result = {"plan": plan, "packages": packages, "ready": False}
    roots = set()
    versions = {}
    for path in (state / "jobs").glob("*/job.json"):
        job = json.loads(path.read_bytes())
        if job.get("plan") != plan:
            continue
        slot = job["slot"]
        if not 1 <= slot <= count or "receipt" in packages[slot - 1]:
            raise ValueError("Ambiguous package receipt.")
        versions[path] = job
        package = packages[slot - 1]
        package.update(phase=job["phase"], outcome=job["outcome"], receipt=str(path.parent))
        roots.add((job.get("repository"), job["base"]))
    if any(p.get("outcome") != "completed" or p["phase"] not in EXPORTED for p in packages):
        result["next"] = "Wait for active packages. Inspect missing, failed or unverified slots before integrating."
        return result
    if len(roots) != 1:
        raise ValueError("Package sources differ.")
    repo, base = roots.pop()
    result["base"] = base
    result["repository"] = repo
    folder = state / "results" / plan
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as scratch:
        tmp = Path(scratch)
        source = state / "sources" / plan
        git = scratch_repository(tmp, source if source.is_dir() else repo, base)
        for package in packages:
            path = Path(package["receipt"])
            patch = (path / "changes.patch").read_bytes()
            if hashlib.sha256(patch).hexdigest() != versions[path / "job.json"].get("patch_sha256"):
                result["next"] = f"Package {package['slot']} differs from its verified export. Check the receipt."
                return result
            package["patchBytes"] = len(patch)
            if not patch:
                continue
            try:
                git("apply", "--cached", "--whitespace=nowarn", "-", data=patch)
            except subprocess.CalledProcessError:
                result["conflict"] = package["slot"]
                result["next"] = "Resolve this package against earlier changes on the controller. Do not apply a partial batch."
                return result
        patch = git("diff", "--cached", "--binary", "--full-index", "--no-ext-diff", "--no-textconv",
                    *([base] if base else []), "--")
        for path, original in versions.items():
            current = json.loads(path.read_bytes())
            phase = current["phase"]
            if phase not in EXPORTED or current != original | {"phase": phase}:
                result["next"] = f"Package {original['slot']} changed during integration. Collect results again."
                return result
            packages[current["slot"] - 1]["phase"] = phase
        result["cleanupPending"] = [p["slot"] for p in packages if p["phase"] == "cleanup-pending"]
        if patch:
            dest = folder / ("combined-" + hashlib.sha256(patch).hexdigest() + ".patch")
            (tmp / "combined.patch").write_bytes(patch)
            (tmp / "combined.patch").replace(dest)
            result["patch"] = str(dest)
        result["ready"] = True
        result["next"] = "Review the diffs and replies, check the base, integrate applicable changes and run the combined project tests. Verify closed receipts."
        return result


if __name__ == "__main__":
    print(json.dumps(combine(Path.home() / ".local/state/t3-boat", sys.argv[1], int(sys.argv[2]))))
