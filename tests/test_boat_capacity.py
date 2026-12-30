"""Exercise the reservation boundary with synthetic personal Boat limits."""

import json
import multiprocessing
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from pathlib import Path
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "bin"), *sys.path]):
    from boat_capacity import reserve


def limits():
    return {
        "machineTypes": [{"type": size, "available": True} for size in ("small", "default", "large")],
        "canStart": True,
        "keepGoing": {"mode": "fail"},
        "nextStartDollars": 0,
        "subscriptionRemainingSeconds": 6_000_000,
        "maxActiveSandboxes": 60,
        "activeSandboxes": 0,
        "starts": {period: {"remaining": 60} for period in ("minute", "hour", "day")},
    }


def request(batch=1, slot=1, count=1, size="default", **extra):
    return dict(batch=f"{batch:032x}", plan="a" * 64, slot=slot, count=count, size=size,
                receipt=f"{batch * 100 + slot:032x}", **extra)


def worker(jobs, data, pipe):
    with pipe:
        try:
            with reserve(jobs, data, 60, lambda *args: limits()):
                pipe.send("running")
                if pipe.recv() == "crash":
                    os._exit(7)
        except RuntimeError as error:
            pipe.send(str(error))


class CapacityTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, T3_BOAT_MAX_JOBS="50"))
        self.jobs = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.limits = limits()

    def test_configured_cap_and_default(self):
        del os.environ["T3_BOAT_MAX_JOBS"]
        with self.assertRaises(RuntimeError), self.claim(request(count=16)):
            self.fail()
        with self.claim(request(count=15)):
            pass
        for value in ("", "0", "-1", "1.5", "51", "03", " 4"):
            os.environ["T3_BOAT_MAX_JOBS"] = value
            with self.assertRaisesRegex(RuntimeError, "T3_BOAT_MAX_JOBS"), self.claim(request(2)):
                self.fail()
        os.environ["T3_BOAT_MAX_JOBS"] = "2"
        self.limits["activeSandboxes"] = 2
        with self.assertRaisesRegex(RuntimeError, "slots"), self.claim(request(2)):
            self.fail()

    def boat(self, *args):
        self.assertEqual(args, ("limits", "--all"))
        return self.limits

    def claim(self, data, ttl=60):
        (self.jobs / data["receipt"]).mkdir(mode=0o700, exist_ok=True)
        return reserve(self.jobs, data, ttl, self.boat)

    def test_full_batch_budget_by_size(self):
        for batch, (size, seconds) in enumerate(
            (("small", 129_600), ("default", 259_200), ("large", 518_400)), start=1
        ):
            with self.subTest(size=size):
                data = request(batch, count=3, size=size)
                self.limits["subscriptionRemainingSeconds"] = seconds - 1
                with self.assertRaisesRegex(RuntimeError, "included"), self.claim(data, 86_400):
                    self.fail()
                self.limits["subscriptionRemainingSeconds"] = seconds
                for slot in (3, 1, 2):
                    with self.claim(request(batch, slot, 3, size), 86_400) as value:
                        self.assertIsNone(value)

    def test_closed_slots_release_capacity_while_siblings_are_active(self):
        with self.claim(request(count=50)):
            with self.claim(request(slot=2, count=50)):
                pass
            with self.claim(request(batch=2)):
                pass

    def test_existing_vms_reduce_remaining_capacity(self):
        self.limits["activeSandboxes"] = 23
        with self.assertRaisesRegex(RuntimeError, "slots"), self.claim(request(count=28)):
            self.fail()
        with self.claim(request(count=27)):
            pass

    def test_live_limits_fail_closed(self):
        for changes in (
            {"activeSandboxes": 59}, {"activeSandboxes": 49}, {"activeSandboxes": -1}, {"canStart": 1},
            {"keepGoing": {"mode": "pay"}}, {"nextStartDollars": 0.01}, {"nextStartDollars": False},
            {"subscriptionRemainingSeconds": float("nan")}, {"subscriptionRemainingSeconds": float("inf")},
            {"machineTypes": [{"type": "default", "available": False}]}, {"machineTypes": []},
            {"starts": {}}, {"starts": None},
        ):
            with self.subTest(changes=changes):
                self.limits = limits() | changes
                with self.assertRaises(RuntimeError), self.claim(request(count=2)):
                    self.fail()
        for period in ("minute", "hour", "day"):
            self.limits = limits()
            self.limits["starts"][period]["remaining"] = 1
            with self.assertRaisesRegex(RuntimeError, "starts"), self.claim(request(count=2)):
                self.fail()

    def test_invalid_requests_cannot_reserve(self):
        for changes in (
            {"count": 51}, {"slot": 0}, {"slot": 2}, {"slot": True}, {"size": "xlarge"},
            {"plan": "z" * 64}, {"batch": "../other"}, {"receipt": "short"},
        ):
            with self.subTest(changes=changes), self.assertRaises(RuntimeError):
                with reserve(self.jobs, request() | changes, 60, self.boat):
                    self.fail()
        for ttl in (True, 0, 86_401):
            with self.assertRaises(RuntimeError), self.claim(request(), ttl):
                self.fail()

    def test_plan_binding_and_replay_survive_release(self):
        first = request(count=2, base="b" * 40)
        second = request(slot=2, count=2, base=first["base"])
        with self.claim(first):
            pass
        for changes in ({"plan": "c" * 64}, {"count": 3}, {"size": "small"}, {"base": None}, {"base": "d" * 40}):
            with self.subTest(changes=changes), self.assertRaises(RuntimeError), self.claim(second | changes):
                self.fail()
        with self.claim(second):
            pass
        with self.assertRaisesRegex(RuntimeError, "already claimed"), self.claim(first | {"receipt": "e" * 32}):
            self.fail()

    def test_other_batches_share_starts_and_included_time(self):
        with self.claim(request(count=2, size="small")):
            second = request(2, count=2, size="large")
            self.limits["starts"]["minute"]["remaining"] = 3
            with self.assertRaisesRegex(RuntimeError, "starts"), self.claim(second):
                self.fail()
            self.limits["starts"]["minute"]["remaining"] = 4
            self.limits["subscriptionRemainingSeconds"] = 299
            with self.assertRaisesRegex(RuntimeError, "included"), self.claim(second):
                self.fail()
            self.limits["subscriptionRemainingSeconds"] = 300
            with self.claim(second):
                pass

    def test_account_counts_in_flight_vm_before_controller_saves_id(self):
        first = request(count=2)
        self.limits["maxActiveSandboxes"] = 2
        with self.claim(first):
            (self.jobs / first["receipt"] / "job.json").write_text('{"phase":"allocating"}')
            self.limits["activeSandboxes"] = 1
            self.limits["starts"]["hour"]["remaining"] = 1
            with self.claim(request(slot=2, count=2)):
                pass

    def test_failed_admission_does_not_hold_a_permanently_spent_slot(self):
        with self.claim(request(count=2)):
            self.limits["activeSandboxes"] = 49
            with self.assertRaisesRegex(RuntimeError, "starts"), self.claim(request(slot=2, count=2)):
                self.fail()
        self.limits = limits()
        with self.claim(request(2, count=50)):
            pass

    def test_live_sandbox_is_not_a_pending_start(self):
        first = request(count=2)
        self.limits["maxActiveSandboxes"] = 2
        self.limits["subscriptionRemainingSeconds"] = 120
        with self.claim(first):
            self.limits["activeSandboxes"] = 1
            self.limits["starts"]["hour"]["remaining"] = 1
            second = request(slot=2, count=2)
            (self.jobs / first["receipt"] / "job.json").write_text('{"sandbox":"vm1","phase":"verified"}')
            with self.claim(second):
                pass
        self.limits["activeSandboxes"] = 0
        self.limits["subscriptionRemainingSeconds"] = 60
        with self.claim(request(2)):
            pass

    def test_expiry_releases_unclaimed_slots_but_keeps_running_slot_and_binding(self):
        with patch("boat_capacity.time.time", return_value=100) as now:
            with self.claim(request(count=50)):
                now.return_value = 159
                with self.assertRaisesRegex(RuntimeError, "50"), self.claim(request(2)):
                    self.fail()
                now.return_value = 160
                with self.assertRaisesRegex(RuntimeError, "expired"), self.claim(request(slot=2, count=50)):
                    self.fail()
                with self.assertRaisesRegex(RuntimeError, "50"), self.claim(request(2, count=50)):
                    self.fail()
                with self.claim(request(2, count=49)):
                    pass
            with self.assertRaises(RuntimeError), self.claim(request(count=1)):
                self.fail()

    def start_worker(self, data):
        (self.jobs / data["receipt"]).mkdir(mode=0o700)
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe()
        process = context.Process(target=worker, args=(self.jobs, data, child))
        process.start()
        child.close()

        def finish():
            if process.is_alive():
                try:
                    parent.send("finish")
                except BrokenPipeError:
                    pass
            process.join(5)
            if process.is_alive():
                process.kill()
                process.join()
            parent.close()

        self.addCleanup(finish)
        self.assertTrue(parent.poll(10), "Another process held the lock during VM execution")
        return process, parent, parent.recv()

    def test_fifty_children_hold_distinct_slots_until_cleanup(self):
        running = Barrier(51, timeout=10)
        finish = Event()

        def child(slot):
            with self.claim(request(slot=slot, count=50), 86_400):
                running.wait()
                self.assertTrue(finish.wait(10))

        with ThreadPoolExecutor(max_workers=50) as workers:
            tasks = [workers.submit(child, i) for i in range(1, 51)]
            try:
                running.wait()
                with self.assertRaisesRegex(RuntimeError, "50"), self.claim(request(2)):
                    self.fail()
            finally:
                finish.set()
            for task in tasks:
                task.result()
        with self.claim(request(3, count=50), 86_400):
            pass

    def test_processes_share_capacity_without_serializing_execution(self):
        _, _, status = self.start_worker(request(count=49))
        self.assertEqual(status, "running")
        _, _, status = self.start_worker(request(2))
        self.assertEqual(status, "running")
        _, _, status = self.start_worker(request(3))
        self.assertIn("50", status)

    def test_crash_requires_cleanup_evidence(self):
        first = request()
        process, pipe, status = self.start_worker(first)
        self.assertEqual(status, "running")
        pipe.send("crash")
        process.join(5)
        self.assertEqual(process.exitcode, 7)
        with self.assertRaisesRegex(RuntimeError, "50"), self.claim(request(2, count=50)):
            self.fail()
        (self.jobs / first["receipt"] / "job.json").write_text(json.dumps({"phase": "closed"}))
        with self.claim(request(2, count=50)):
            pass
