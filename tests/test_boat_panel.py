"""Shared T3 fixtures and native guest session tests."""

import contextlib
import json
import socket
import subprocess
import sys
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT / "bin"), *sys.path]):
    import boat_panel


class GuestSessionTests(unittest.TestCase):
    def test_guest_cannot_expand_authority_or_redirect_authorization(self):
        job = Mock()
        token = "private-test-token"

        def issue(scopes):
            job.guest.return_value = json.dumps({"sessionId": "sid", "token": token, "scopes": scopes})
            with boat_panel.session(job, datetime.now(UTC) + timedelta(minutes=16)) as bearer:
                return boat_panel.ticket(job, "url", bearer)

        with (
            patch("boat_panel.pairing_target", return_value={"port": 4321}),
            patch("boat_panel.HTTPConnection") as http,
        ):
            scopes = ["orchestration:operate", "orchestration:read"]
            for bad in [scopes + ["access:write"], [], ["orchestration:read"], None]:
                with self.assertRaises(RuntimeError):
                    issue(bad)
            http.assert_not_called()
            response = http.return_value.getresponse.return_value
            response.status = 302
            with self.assertRaises(RuntimeError) as error:
                issue(scopes)
            self.assertNotIn(token, str(error.exception))
            response.status = 200
            response.read.return_value = b'{"ticket":"one-use"}'
            self.assertEqual(issue(scopes), (4321, "one-use"))
            self.assertEqual(job.guest.call_args.args, ("panel-revoke", "sid"))
            self.assertIn(int(job.guest.call_args_list[-2].args[-1]), (959, 960))
            job.guest.reset_mock()
            with self.assertRaisesRegex(RuntimeError, "expired"), boat_panel.session(job, datetime.now(UTC)):
                self.fail("An expired job obtained a session.")
            job.guest.assert_not_called()

class T3Fixture:
    def __init__(self, root, role, name):
        self.name = name
        self.home = root / role
        self.work = self.home / "t3-workspace"
        self.home.mkdir()
        (self.home / ".boat-test-home").touch()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        data = self.home / ".boat-t3/server"
        self.env = {
            "HOME": str(self.home),
            "T3CODE_HOME": str(data),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "PATH": f"{root}/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "T3CODE_TELEMETRY_ENABLED": "false",
            "T3CODE_PORT_DISCOVERY": "0",
            "CI": "1",
            "BOAT_TEST_PORT": str(self.port),
            "NO_PROXY": "127.0.0.1,localhost",
            "HTTPS_PROXY": "http://127.0.0.1:1",
            "HTTP_PROXY": "http://127.0.0.1:1",
        }
        self.work.mkdir()
        self.command("git", "init", "--quiet", "-b", "main")
        self.command(
            "git",
            "-c",
            "user.name=Local",
            "-c",
            "user.email=local@example.invalid",
            "commit",
            "--allow-empty",
            "-qm",
            "fixture",
        )
        self.command("t3", "environment", "name", name)
        self.command("t3", "project", "add", ".", "--title", name)
        path = data / "userdata/settings.json"
        settings = json.loads(path.read_text())
        agents = {
            "fixture": {
                "source": "local",
                "commandPath": str(root / "bin/node"),
                "commandArgs": [str(ROOT / "tests/fixtures/boat-acp.mjs"), role],
            }
        }
        settings["providerInstances"] = {
            key: {"driver": "acpRegistry", "enabled": True, "displayName": key, "config": config}
            for key, config in agents.items()
        }
        path.write_text(json.dumps(settings))

    def command(self, *cmd):
        return subprocess.check_output(
            cmd, cwd=self.work, env=self.env, timeout=35, stderr=subprocess.PIPE
        ).decode()

    def t3(self, *args):
        return json.loads(self.command("t3", *args, "--json"))

    def guest(self, action, *args):
        return self.command("bash", ROOT / "files/boat-t3.sh", action, *args)

    def start_parent(self):
        # T3 may still advertise only its provisional model during provider discovery.
        deadline = time.monotonic() + 20
        while True:
            try:
                return self.t3(
                    "thread", "start", ".", "READY", "--provider", "fixture", "--model", "fixture", "--wait"
                )["threadId"]
            except subprocess.CalledProcessError as error:
                if (
                    b"Model fixture is not advertised by provider fixture" not in error.stderr
                    or time.monotonic() >= deadline
                    or self.t3("thread", "list", "--project", ".")
                ):
                    raise

    @contextlib.contextmanager
    def serve(self):
        with subprocess.Popen(
            ["t3", "serve", "--host", "127.0.0.1", "--port", str(self.port), "."],
            cwd=self.work,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        ) as server:
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline and server.poll() is None:
                    try:
                        if (self.home / "models-ready").exists() and self.t3(
                            "thread", "list", "--project", "."
                        ) == []:
                            break
                    except subprocess.CalledProcessError:
                        pass
                    time.sleep(0.15)
                else:
                    raise AssertionError("The local T3 fixture did not start with an empty project.")
                yield self
            finally:
                server.terminate()
                try:
                    server.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    server.kill()
