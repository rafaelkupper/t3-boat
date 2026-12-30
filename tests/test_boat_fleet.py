"""Run a native delegate between two disposable T3 servers with synthetic providers."""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from test_boat_panel import T3Fixture, ROOT
with patch.object(sys, "path", [str(ROOT / "bin"), *sys.path]):
    import boat_fleet as fleet


class Parent(T3Fixture):
    def __init__(self, root):
        (root / "bin").mkdir()
        for exe in ("node", "t3"):
            (root / "bin" / exe).symlink_to(shutil.which(exe))
        super().__init__(root, "native", "Isolated controller")

    def call(self, name, **args):
        response = self.home / "response"
        response.unlink(missing_ok=True)
        (self.home / "request").write_text(json.dumps({"name": name, "arguments": args}))
        self.t3("thread", "send", self.parent, "NATIVE_CALL")
        for _ in range(600):
            if response.exists():
                break
            time.sleep(.1)
        result = json.loads(response.read_bytes())
        if "failure" in result:
            raise RuntimeError(result["failure"][:500])
        return result


def completed(guest, run=None):
    for _ in range(60):
        rows = guest.t3("thread", "list")
        if rows and rows[0]["status"] == "completed" and (not run or rows[0]["latestRunId"] == run):
            return rows[0]
        time.sleep(.2)
    raise AssertionError("Missing completed guest run")


class NativeTests(unittest.TestCase):
    def test_remote_controls(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            parent = Parent(root)
            job = fleet.Job("a"*32, fleet.Profile("test", "fake", 0, "claude-subscription", "claudeAgent"),
                            86400, "fleet", "fixture", runtime_mode="full-access")
            guest = T3Fixture(root, "native-guest", job.name)
            settings = guest.home / ".boat-t3/server/userdata/settings.json"
            config = json.loads(settings.read_bytes())
            providers = config["providerInstances"]
            providers["alternate"] = {**providers["fixture"], "displayName": "Alternative"}
            settings.write_text(json.dumps(config))
            job.guest = guest.guest
            with guest.serve(), parent.serve(), patch.dict(os.environ, parent.env, clear=True):
                parent.parent = parent.start_parent()
                code = """
                    import { prepareFleet } from "./boat_fleet.mjs";
                    const id = await prepareFleet({parentThreadId: process.argv[1], model: "claude-opus-5-6",
                      effort: "xhigh", packages: Array.from({length:12}, (_,i) => ({task: "part "+i}))});
                    console.log(id);
                """
                plan = subprocess.check_output(["node", "--input-type=module", "-e", code, parent.parent],
                                                text=True, cwd=ROOT / "bin", timeout=35).strip()
                state = parent.home / ".local/state/t3-boat"
                with patch.object(fleet, "STATE", state):
                    data = fleet.load(plan)
                    self.assertEqual(data["native"]["runtimeMode"], "full-access")
                    self.assertEqual(data["sourceRoot"], str(parent.work))
                    self.assertEqual(data["packages"][11]["task"], "part 11")
                try:
                    fleet.link(job, root, f"http://127.0.0.1:{guest.port}")
                    remote = dict(environmentId=job.environment)
                    parent.call("orchestrator_capabilities", **remote)
                    task = parent.call("delegate_task", task="CHECK_GUEST", interactionMode="default",
                                       runtimeMode="inherit", isolation="shared",
                                       target=dict(**remote, projectId=job.project_id,
                                                   providerInstanceId="fixture", model="fixture"))
                    self.assertTrue(task["taskId"])
                    child = completed(guest)
                    self.assertEqual(child["runtimeMode"], "full-access")
                    job.thread = child["threadId"]
                    remote.update(threadId=job.thread)
                    for provider, model in [("fixture", "second"), ("alternate", "fixture")]:
                        parent.call("t3_thread_configure", **remote, modelSelection=dict(instanceId=provider, model=model))
                        sent = parent.call("t3_thread_send", **remote, message="FOLLOW UP", mode="queue")
                        row = completed(guest, sent["runId"])
                        self.assertEqual((row["providerInstanceId"], row["model"]), (provider, model))
                    busy = parent.call("t3_thread_send", **remote, message="BUSY_FIXTURE", mode="queue")
                    time.sleep(1)
                    steer = parent.call("t3_thread_send", **remote, message="LIVE_CORRECTION", mode="steer")
                    self.assertEqual(steer["runId"], busy["runId"])
                    completed(guest, busy["runId"])
                    image = root / "reference.png"
                    image.write_bytes(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="))
                    fleet.guest_rpc(job, action="image", threadId=job.thread, paths=[str(image)], message="")
                    for _ in range(30):
                        show = guest.t3("thread", "show", job.thread)
                        if show["messages"][-1]["text"] == "GUEST_IMAGE_BYTES_VERIFIED":
                            break
                        time.sleep(.2)
                    self.assertEqual(show["messages"][-1]["text"], "GUEST_IMAGE_BYTES_VERIFIED")
                    self.assertEqual([r["threadId"] for r in guest.t3("thread", "list")], [job.thread])
                finally:
                    job.unlink()
                self.assertEqual(parent.t3("environment", "list"), [])


class LifecycleTests(unittest.TestCase):
    def test_interrupted_or_changed_run_does_not_destroy_machine(self):
        from unittest.mock import Mock
        job = Mock(thread=None, exported_run="old", outcome="completed", settled=fleet.Job.settled)
        current = dict(status="interrupted", threadId="thread", latestRunId="new")
        job.current.return_value = current
        self.assertFalse(fleet.sync(job, None, True))
        self.assertEqual(job.outcome, "interrupted")
        job.export.assert_not_called()
        current["status"] = "running"
        self.assertFalse(fleet.sync(job, None, True))
        current["status"] = "completed"
        job.current.side_effect = [current, dict(current, latestRunId="next")]
        def export(out, row):
            job.outcome = "completed"
            job.exported_run = row["latestRunId"]
        job.export.side_effect = export
        self.assertFalse(fleet.sync(job, None, True))
        job.current.side_effect = None
        self.assertTrue(fleet.sync(job, None, True))
        job.export.assert_called_once()
        job.close.assert_not_called()

    def test_one_controller_per_slot_and_resume_only_after_loss(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(fleet, "JOBS", Path(directory)), \
                patch.object(fleet, "spawn") as spawn:
            plan = "a" * 64
            out = fleet.receipt(plan, 1)
            fleet.start(plan, 1)
            fleet.start(plan, 1)
            spawn.assert_called_once_with("worker", plan, 1, None)
            job = fleet.Job(out.name, fleet.Profile("fixture","id",2,"chatgpt-subscription","codex"),
                            86400, "fleet", "gpt-6.2-sol", project_id="p", address="http://127.0.0.1:5000")
            job.save(out, "linked")
            with fleet.control(out):
                fleet.recover(out, plan, 1)
                self.assertEqual(spawn.call_count, 1)
            fleet.recover(out, plan, 1)
            spawn.assert_called_with("resume", plan, 1)
            job.save(out, "closed")
            fleet.recover(out, plan, 1)
            self.assertEqual(spawn.call_count, 2)

    def test_worker_uses_selected_sources_and_releases_its_reservation(self):
        from test_boat_delegate import LocalBoat
        import tarfile
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            api = LocalBoat("default")
            api.usage["usage"] = []
            repo = root / "working"
            repo.mkdir()
            (repo / "new").write_text("current")
            (repo / "other").write_text("different")
            data = dict(model="claude-opus-5-6", size="default", workspace="project", sourceRoot=str(repo),
                        native=dict(runtimeMode="full-access"), packages=[dict(task="work", paths=["new"])])
            plan = "a"*64
            with (patch.object(fleet, "STATE", root), patch.object(fleet, "JOBS", root / "jobs"),
                  patch.object(fleet, "boat", api), patch.dict(fleet.Job.create.__globals__, boat=api),
                  patch.object(fleet.Job, "prepare", autospec=True) as prepare, patch.object(fleet,"serve") as serve):
                out = fleet.receipt(plan, 1)
                out.mkdir(parents=True)
                def inspect(job, source):
                    self.assertEqual((job.ttl, job.runtime_mode), (86400, "full-access"))
                    with tarfile.open(source) as archive:
                        self.assertEqual(archive.getnames(), ["new"])
                        self.assertEqual(archive.extractfile("new").read(), b"current")
                prepare.side_effect = inspect
                fleet.worker(plan, 1, data, out)
                serve.assert_called_once()
                self.assertEqual((api.created, api.removed), (1, 1))
                self.assertEqual(fleet.describe(out)["phase"], "closed")
                self.assertFalse(api.sandboxes or api.environments)

    def test_forward_restart_and_explicit_release(self):
        from contextlib import nullcontext
        from datetime import UTC, datetime, timedelta
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            job = Mock(phase="linked", project_id="project", address="http://127.0.0.1:3845",
                       expires=(datetime.now(UTC) + timedelta(hours=1)).isoformat())
            job.tunnel.side_effect = [nullcontext((Mock(poll=lambda: 1), job.address)),
                                      nullcontext((Mock(poll=lambda: None), job.address))]
            (out / "finish").touch()
            with patch.object(fleet, "pairing_target") as target, patch.object(fleet, "sync", return_value=True), \
                    patch.object(fleet.time, "sleep"):
                fleet.serve(job, out)
            self.assertEqual(target.call_count, 2)
            self.assertEqual([call.args for call in job.tunnel.call_args_list], [(3845,), (3845,)])
            job.unlink.assert_called_once()
            job.create.assert_not_called()
