"""Exercise native Boat lifecycle in disposable homes."""

import contextlib
import io
import hashlib
import json
import sys
from datetime import UTC, datetime, timedelta
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from test_boat_panel import ROOT
with patch.object(sys, "path", [str(ROOT / "bin"), *sys.path]):
    import boat_job

VM = "bx_23456789"


def records(credential="chatgpt-subscription"):
    return {
        "ai proxy": {"accountId": "private-account", "org": False, "enabled": True},
        "key status": {"enabled": False},
        "ai profiles": {
            "profiles": [
                {
                    "name": "t3-test",
                    "id": "private-id",
                    "canManage": True,
                    "isDefault": False,
                    "owner": {"kind": "personal", "id": "private-account", "aiProxyEnabled": True},
                    "connected": [credential],
                    "customApis": [],
                    "accounts": {},
                }
            ]
        },
        "env list": {
            "environments": [
                {
                    "name": "t3-test",
                    "isDefault": False,
                    "credentialProfileId": "private-id",
                    "safeForThirdParties": True,
                    "proxyAiCredentials": True,
                    "latestVersionNumber": 3,
                    "passGithub": True,
                    "passSecrets": True,
                    "passSandboxCredentials": True,
                    "effective": {"passSecrets": False, "passGithub": False, "passSandboxCredentials": False},
                }
            ]
        },
    }


class LocalBoat:
    def __init__(self, size="large"):
        self.data = records()
        self.profile = self.data["ai profiles"]["profiles"][0]
        self.env = self.data["env list"]["environments"][0]
        self.data["limits --all"] = dict(canStart=True, nextStartDollars=0,
                                          machineTypes=[dict(type=t, available=True) for t in boat_job.RATES])
        self.usage = dict(sandboxId=VM, proxied=True, blocked=False, credentialProfileId="private-id")
        self.network = dict(inbound="boat-only", inboundAllow=["203.0.113.3"])
        self.sandboxes, self.uploads, self.vm = [], [], {}
        self.size = size
        self.data["limits --all"].update(
            activeSandboxes=0, maxActiveSandboxes=30, subscriptionRemainingSeconds=3_000_000, keepGoing={"mode": "fail"},
            starts={k: {"remaining": 30} for k in ("minute", "hour", "day")},
        )
        self.profile.update(name="default", isDefault=True, connected=list(boat_job.PROVIDERS))
        self.environments = self.data["env list"]["environments"]
        self.environments.clear()
        self.env["effective"]["passAgentsCredentials"] = False
        self.created = self.removed = 0

    def __call__(self, *args, timeout=None):
        match args:
            case ("ai", "accounts", credential, "--profile", "private-id"):
                return {"profileId": "private-id", "credential": credential, "accounts": [{"active": True}]}
            case ("env", "new", name, "--safe-for-third-parties", "true"):
                assert not self.environments
                self.env.update(id="owned", name=name, latestVersionNumber=1, proxyAiCredentials=False)
                self.environments.append(self.env)
                self.created += 1
                return {"environments": self.environments}
            case ("env", "set", name, "--safe-for-third-parties", "true",
                  "--proxy-ai-credentials", "true", "--credential-profile", "private-id"):
                assert self.env["name"] == name
                self.env.update(latestVersionNumber=2, proxyAiCredentials=True)
                return {"environments": self.environments}
            case ("env", "rm", name):
                assert self.env["name"] == name and not self.sandboxes
                self.environments.clear()
                self.removed += 1
                return {}
            case ("new", *options):
                self.ttl = int(options[options.index("--ttl") + 1])
                assert options[options.index("--type") + 1] == self.size
                assert options[options.index("--environment") + 1] == self.env["name"]
                self.label = options[options.index("--label") + 1]
                name = options[options.index("--name") + 1]
                self.sandboxes.append({"id": VM, "labels": {"t3-boat": self.label.split("=")[1]}, "name": name})
                self.vm.update(type=self.size, environmentVersion=2)
                return {"id": VM}
            case ("list", "--all", *rest):
                return {"pageInfo": {"hasMore": False}, "sandboxes": self.sandboxes}
            case ("info", "bx_23456789"):
                return {"sandbox": dict(id=VM, network=self.network, ttlSeconds=self.ttl,
                                        archiveAfter=(datetime.now(UTC) + timedelta(seconds=self.ttl)).isoformat(),
                                        monitoring=False, snapshots=False, environment=self.env["name"], **self.vm)}
            case ("network", "get", "bx_23456789"):
                return {"network": self.network}
            case ("ai", "usage", "bx_23456789"):
                return self.usage
            case ("delete", "bx_23456789", "--yes"):
                self.sandboxes.clear()
                return {}
            case ("scp", *_):
                self.uploads.append(args)
                raise AssertionError("Unexpected upload")
        return self.data[" ".join(args)]


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.root), "T3CODE_THREAD_ID": "child"}))
        self.api = LocalBoat()
        self.state = vars(boat_job)
        self.enterContext(patch.dict(self.state, boat=self.api))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def provision(self, job):
        try:
            job.create(self.root)
            job.prepare(self.root / "absent")
        finally:
            job.close(self.root)

    def job(self, provider="codex", size="large"):
        credential = "claude-subscription" if provider == "claudeAgent" else "chatgpt-subscription"
        key = uuid.uuid4().hex
        profile = boat_job.Profile(boat_job.panel_name(provider, key), "private-id", 0, credential, provider)
        self.api.usage["usage"] = []
        return boat_job.Job(key, profile, 1800, "fleet", "test", size=size)

    def test_preflight_covers_the_whole_lifetime_and_all_three_sizes(self):
        limits = self.api.data["limits --all"]
        for size, seconds in (("small", 43_200), ("default", 86_400), ("large", 172_800)):
            with self.subTest(size=size):
                limits["subscriptionRemainingSeconds"] = seconds
                boat_job.check_compute(86_400, size)
                limits["subscriptionRemainingSeconds"] -= 1
                with self.assertRaisesRegex(RuntimeError, "included"):
                    boat_job.check_compute(86_400, size)
                offer = next(row for row in limits["machineTypes"] if row["type"] == size)
                offer["available"] = False
                with self.assertRaisesRegex(RuntimeError, "does not offer"):
                    boat_job.check_compute(86_400, size)
                offer["available"] = True
        with self.assertRaises(RuntimeError):
            boat_job.check_compute(10, "unknown")
        self.assertEqual(self.api.created, 0)

    def test_account_limits_are_checked_again_after_environment_creation(self):
        for setting in ({"keepGoing": {"mode": "pay"}}, {"activeSandboxes": 30}):
            self.api = LocalBoat()
            self.state["boat"] = self.api
            job = self.job()
            boat_job.check_compute(job.ttl, job.size)
            self.api.data["limits --all"].update(setting)
            with self.subTest(setting=setting), self.assertRaises(RuntimeError):
                job.create(self.root)
            self.assertEqual(self.api.created, 1)
            self.assertFalse(self.api.sandboxes)
            job.close(self.root)

    def test_both_providers_route_to_the_selected_size_and_cleanup(self):
        for provider in ("codex", "claudeAgent"):
            for size in ("small", "default", "large"):
                with self.subTest(provider=provider, size=size):
                    self.api.size = size
                    self.api.data["limits --all"]["subscriptionRemainingSeconds"] = 10020
                    job = self.job(provider, size)
                    job.create(self.root)
                    self.assertEqual(job.phase, "verified")
                    self.assertEqual(self.api.vm["type"], size)
                    self.assertEqual(job.profile.version, 2)
                    self.assertEqual(job.environment_id, "owned")
                    saved = boat_job.Job.load(self.root)
                    self.assertEqual(saved.size, size)
                    saved.close(self.root)
                    self.assertEqual(saved.phase, "closed")
                    self.assertFalse(self.api.environments or self.api.sandboxes)
        self.assertEqual((self.api.created, self.api.removed), (6, 6))

    def test_wrong_machine_cannot_receive_a_file(self):
        job = self.job()
        def wrong(*args, **kwargs):
            data = self.api(*args, **kwargs)
            if args[0] == "info":
                data["sandbox"]["type"] = "small"
            return data
        with patch.dict(self.state, boat=wrong), self.assertRaisesRegex(RuntimeError, "VM does not match"):
            self.provision(job)
        self.assertEqual((self.api.created, self.api.removed), (1, 1))
        self.assertFalse(self.api.uploads or self.api.sandboxes)

    def test_cleanup_ignores_replaced_environments_and_retries_only_owned_ones(self):
        job = self.job()
        job.create(self.root)
        self.api.env["id"] = "replaced"
        with self.assertRaisesRegex(RuntimeError, "identity"):
            job.close(self.root)
        self.assertEqual(job.phase, "cleanup-pending")
        self.assertEqual(self.api.removed, 0)
        self.assertFalse(self.api.sandboxes)
        self.api.env["id"] = "owned"
        boat_job.Job.load(self.root).close(self.root)
        self.assertEqual(self.api.removed, 1)

    def test_failed_setup_cleans_up_without_starting_a_vm(self):
        job = self.job()
        def reject(*args, **kwargs):
            if args[:2] == ("env", "set"):
                raise RuntimeError("rejected")
            return self.api(*args, **kwargs)
        with patch.dict(self.state, boat=reject), self.assertRaisesRegex(RuntimeError, "rejected"):
            self.provision(job)
        self.assertEqual((self.api.created, self.api.removed), (1, 1))
        self.assertIsNone(job.sandbox)

    def test_lost_environment_reply_leaves_a_receipt_without_deleting_by_name(self):
        job = self.job()
        def lose(*args, **kwargs):
            data = self.api(*args, **kwargs)
            if args[:2] == ("env", "new"):
                raise RuntimeError("lost reply")
            return data
        with patch.dict(self.state, boat=lose), self.assertRaisesRegex(RuntimeError, "Unconfirmed environment"):
            self.provision(job)
        pending = boat_job.Job.load(self.root)
        self.assertEqual(pending.phase, "cleanup-pending")
        with self.assertRaisesRegex(RuntimeError, "Unconfirmed environment"):
            pending.close(self.root)
        self.assertEqual((self.api.created, self.api.removed), (1, 0))
        self.assertFalse(self.api.sandboxes)

    def test_lost_vm_reply_uses_the_unique_label_without_creating_another_vm(self):
        job = self.job()
        def lose(*args, **kwargs):
            data = self.api(*args, **kwargs)
            if args[0] == "new":
                raise RuntimeError("lost reply")
            return data
        with patch.dict(self.state, boat=lose), self.assertRaisesRegex(RuntimeError, "lost reply"):
            self.provision(job)
        self.assertEqual(job.phase, "closed")
        self.assertEqual(job.sandbox, VM)
        self.assertFalse(self.api.sandboxes or self.api.environments)
        self.assertEqual((self.api.created, self.api.removed), (1, 1))

    def test_export_after_provider_switch_checks_the_final_subscription(self):
        job = self.job("claudeAgent")
        job.sandbox, job.thread = VM, "guest"
        thread = dict(threadId=job.thread, latestRunId="turn", status="completed",
                      providerInstanceId="codex", model="gpt-test", interactionMode="default",
                      runtimeMode=job.runtime_mode, worktreePath=None, pendingRequestCount=0, activeRunId=None)
        files = {
            "thread.json": json.dumps(dict(thread=thread, messages=[
                dict(role="assistant", runId="turn", text="done")
            ])).encode(),
            "model.json": json.dumps(dict(instanceId="codex", model="gpt-test")).encode(),
            "changes.patch": b"",
        }
        checks = "\n".join(f"{hashlib.sha256(data).hexdigest()}  {name}" for name, data in files.items())

        def download(action, *args, **kwargs):
            if action == "scp":
                Path(args[1]).write_bytes(files[Path(args[0]).name])
                return
            return self.api(action, *args, **kwargs)

        with patch.dict(self.state, boat=download), patch.object(job, "guest", return_value=checks), \
                patch.object(job, "current", return_value=thread):
            with self.assertRaisesRegex(RuntimeError, "proxied model call"):
                job.export(self.root, thread)
            self.assertEqual(job.outcome, "unverified")
            self.api.usage["usage"] = [dict(credential="chatgpt-subscription", model="gpt-test", requests=1, errors=0)]
            self.assertEqual(job.export(self.root, thread), "done")
            self.assertEqual(job.outcome, "completed")

    def test_no_profile_mutations_or_api_key_fallback(self):
        for field, value in (
            ("connected", ["openai-api-key", "chatgpt-subscription"]),
            ("connected", ["claude-subscription"]),
            ("isDefault", False),
            ("customApis", ["api"]),
            ("canManage", False),
        ):
            with self.subTest(field=field), patch.dict(self.api.profile, {field: value}), self.assertRaises(RuntimeError):
                boat_job.panel_profile(self.api, "codex")
        self.assertEqual(self.api.created, 0)
