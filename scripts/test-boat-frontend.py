"""Exercise a disposable T3 runtime through the controller's native delegate fixture."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_boat_fleet import Parent, T3Fixture, completed, fleet


def check(runtime):
    runtime = runtime.resolve()
    if runtime.is_relative_to((Path.home() / ".t3/runtime").resolve()):
        sys.exit("Pass a disposable copy of the version directory.")
    browser_script = Path(__file__).resolve().with_suffix(".mjs")
    browsers = Path.home() / "Library/Caches/ms-playwright"
    chromium = os.getenv("T3_TEST_CHROMIUM", "")
    os.environ["PATH"] = f"{runtime}:{os.environ['PATH']}"
    with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
        root = Path(directory).resolve()
        parent = Parent(root)
        if (root / "bin/t3").resolve() != runtime / "t3":
            sys.exit("Fixture picked up a different runtime.")
        job = fleet.Job("a" * 32, fleet.Profile("test", "fake", 0, "claude-subscription", "claudeAgent"),
                        86400, "fleet", "fixture", runtime_mode="full-access")
        guest = T3Fixture(root, "native-guest", job.name)
        job.guest = guest.guest
        tunnel = stack.enter_context(ExitStack())
        tunnel.enter_context(guest.serve())
        stack.enter_context(parent.serve())
        stack.enter_context(patch.dict(os.environ, parent.env, clear=True))
        base = f"http://127.0.0.1:{parent.port}"
        with urllib.request.urlopen(base, timeout=5) as response:
            assert response.read() == (runtime / "client/index.html").read_bytes()
        with urllib.request.urlopen(base + "/.well-known/t3/environment", timeout=5) as response:
            primary = json.load(response)["environmentId"]
        parent.parent = parent.start_parent()
        fleet.link(job, root, f"http://127.0.0.1:{guest.port}")
        parent.call("orchestrator_capabilities", environmentId=job.environment)
        parent.call("delegate_task", task="CHECK_GUEST", interactionMode="default", runtimeMode="inherit",
                    isolation="shared", target=dict(environmentId=job.environment, projectId=job.project_id,
                                                   providerInstanceId="fixture", model="fixture"))
        job.thread = completed(guest)["threadId"]
        receipt = parent.home / ".local/state/t3-boat/jobs" / job.key
        receipt.mkdir(parents=True)
        job.save(receipt, "linked")
        token = parent.t3("auth", "pairing", "create", "--ttl", "2m")["credential"]
        config = dict(base=base, parent=parent.parent, primary=primary, guest=job.environment, token=token)
        env = dict(parent.env, PLAYWRIGHT_BROWSERS_PATH=str(browsers), T3_TEST_CHROMIUM=chromium)
        with subprocess.Popen(["node", browser_script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True, env=env) as browser:
            def send(line):
                browser.stdin.write(line + "\n")
                browser.stdin.flush()

            send(json.dumps(config))
            for step in ("paired", "retained", "removed"):
                if browser.stdout.readline().strip() != step:
                    raise AssertionError(f"Failed before {step}")
                print(step, flush=True)
                if step == "paired":
                    job.unlink()
                    tunnel.close()
                    job.save(receipt, "cleanup-pending")
                    send("disconnected")
                elif step == "retained":
                    job.save(receipt, "closed")
                    send("closed")
            if browser.wait():
                raise AssertionError("Browser failed")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
