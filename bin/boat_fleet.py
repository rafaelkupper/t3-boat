"""Own the VM and its link independently of the remote T3 thread's turns."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path

import boat_agents
import boat_panel
from boat_capacity import MAX_TTL, _locked, reserve
from boat_profile import Profile, panel_profile
from boat_panel import pairing_target
from boat_job import Job, boat, command, control, snapshot, panel_name

HERE = Path(__file__).resolve().parent
STATE = Path.home() / ".local/state/t3-boat"
JOBS = STATE / "jobs"


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def load(plan):
    if not re.fullmatch("[a-f0-9]{64}", plan):
        raise ValueError("Invalid fleet plan.")
    raw = (STATE / "plans" / plan).read_text()
    if digest(raw) != plan:
        raise ValueError("Plan changed.")
    data = json.loads(raw)
    if not data.get("native"):
        raise ValueError("Expected a native fleet plan.")
    return data


def receipt(plan, slot):
    return JOBS / digest(f"fleet:{plan}:{slot}")[:32]


def guest_rpc(job, **payload):
    # Only a one-use ticket crosses stdin. The long-lived link is managed by T3.
    with boat_panel.session(job, datetime.now(UTC) + timedelta(minutes=2)) as token:
        port, ticket = boat_panel.ticket(job, job.address, token)
        result = json.loads(command("node", HERE / "boat_fleet.mjs", "guest",
                                    stdin=json.dumps(dict(payload, port=port, ticket=ticket)).encode(), timeout=90))
    if result.get("error"):
        raise RuntimeError(result["error"])
    return result


def link(job, out, address):
    job.environment = pairing_target(job, address)["environment"]
    job.address = address
    job.save(out, "linking")
    job.project_id = guest_rpc(job, action="project", name=job.name)["projectId"]
    scopes = {"orchestration:read", "orchestration:operate"}
    if job.runtime_mode == "full-access":
        scopes.update(("settings:write", "source-control:write"))
    pair = json.loads(job.guest("pair-full" if job.runtime_mode == "full-access" else "pair"))
    code = pair["credential"]
    if set(pair.get("permissions", pair.get("scopes", []))) != scopes or not re.fullmatch(r"\S+", code):
        raise RuntimeError("Guest pairing permissions did not match the parent.")
    command("t3", "environment", "link", "--access", job.runtime_mode, "--from", "-",
            stdin=f"{address} {code}\n".encode())
    links = job.links()
    if len(links) != 1 or links[0]["environmentId"] != job.environment or links[0]["access"] != job.runtime_mode:
        raise RuntimeError("T3 could not verify the native environment link.")
    job.save(out, "linked")


def sync(job, out, finish=False):
    """Each completed turn is a checkpoint. Only an independent finish request releases the VM."""
    current = job.current()
    if not current:
        return False
    job.thread = current["threadId"]
    if not job.settled(current):
        job.outcome = None
        job.save(out, "running")
        return False
    if current["status"] != "completed":
        job.outcome = current["status"]
        job.save(out, "linked")
        return False
    if job.exported_run != current["latestRunId"] or job.outcome != "completed":
        job.export(out, current)
    if finish:
        latest = job.current()
        return bool(latest and job.settled(latest) and latest["latestRunId"] == job.exported_run
                    and latest["status"] == "completed")
    return False


def monitor(job, out, tunnel):
    deadline = datetime.fromisoformat(job.expires)
    finish = out / "finish"
    cancel = out / "cancel"
    while datetime.now(UTC) < deadline:
        if cancel.exists():
            job.outcome = "cancelled"
            return
        if tunnel.poll() is not None:
            raise ConnectionError("The forward exited.")
        closing = finish.exists()
        try:
            done = sync(job, out, closing)
            (out / "notice").unlink(missing_ok=True)
            if done:
                return
            if closing:
                finish.unlink(missing_ok=True)
                (out / "notice").write_text("Still active or no completed turn. Finish again after the reply.")
        except (RuntimeError, OSError, ValueError, KeyError, TypeError) as error:
            # Losing connectivity or failing to export must never destroy a running VM.
            (out / "notice").write_text(str(error)[:400])
            finish.unlink(missing_ok=True)
        for _ in range(20):
            if cancel.exists() or finish.exists() or tunnel.poll() is not None:
                break
            time.sleep(1)


def serve(job, out):
    port = int(job.address.rsplit(":", 1)[1]) if job.address else 0
    while True:
        try:
            with job.tunnel(port) as (tunnel, address):
                if job.address is None:
                    link(job, out, address)
                    port = int(address.rsplit(":", 1)[1])
                else:
                    pairing_target(job, address)
                monitor(job, out, tunnel)
                # Revoke the link while the guest endpoint is still reachable.
                job.save(out, "cleanup-pending")
                job.unlink()
                return
        except (RuntimeError, OSError, ValueError) as error:
            if not job.project_id or job.phase == "linking" or job.phase == "cleanup-pending":
                raise
            if (out / "cancel").exists() or datetime.now(UTC) >= datetime.fromisoformat(job.expires):
                return
            (out / "notice").write_text(f"Restoring the private forward. {error}")
            time.sleep(3)


def worker(plan, slot, data, out, agent_sha256=None):
    provider = "claudeAgent" if data["model"].startswith("claude-") else "codex"
    profile_id, credential = panel_profile(boat, provider)
    key = out.name
    profile = Profile(panel_name(provider, key), profile_id, 0, credential, provider)
    job = Job(key, profile, MAX_TTL, "fleet", data["model"], size=data["size"], plan=plan, slot=slot,
              runtime_mode=data["native"]["runtimeMode"], effort=data.get("effort"))
    packages = data["packages"]
    with tempfile.TemporaryDirectory() as scratch:
        source = Path(scratch) / "source.tar"
        if agent_sha256 is not None:
            with sys.stdin.buffer as stream:
                archive = stream.read()
            if not archive or hashlib.sha256(archive).hexdigest() != agent_sha256:
                raise RuntimeError("Agent configuration changed before allocation.")
            source.with_name("agents.tar.gz").write_bytes(archive)
            job.agent_sha256 = agent_sha256
            del archive
        if data["workspace"] == "project":
            all_paths = None
            if all(p.get("paths") for p in packages):
                all_paths = sorted({path for p in packages for path in p["paths"]})
            snapshot(Path(data["sourceRoot"]), source, job, packages[slot - 1].get("paths"),
                            store=STATE / "sources" / plan, all_paths=all_paths)
        request = dict(batch=plan[:32], plan=plan, receipt=key, count=len(packages), size=job.size,
                       slot=slot, base=job.base)
        if (out / "cancel").exists():
            job.save(out, "closed")
            return
        with reserve(JOBS, request, job.ttl, boat):
            job.save(out, "allocating")
            try:
                job.create(out)
                job.prepare(source)
                source.with_name("agents.tar.gz").unlink(missing_ok=True)
                serve(job, out)
            finally:
                job.close(out)


def start(plan, slot, config=None):
    out = receipt(plan, slot)
    try:
        out.mkdir(mode=0o700, parents=True)
    except FileExistsError:
        return
    spawn("worker", plan, slot, config)


def spawn(action, plan, slot, config=None):
    command = [sys.executable, "-B", __file__, action, plan, str(slot)]
    if config:
        command.append(config.name)
    # Each detached worker inherits a separate read handle to the same temporary snapshot.
    with (config.open("rb") if config else nullcontext(subprocess.DEVNULL)) as stream:
        subprocess.Popen(command, start_new_session=True, stdin=stream, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)


def recover(out, plan, slot):
    # A dead controller must never cause a second allocation for the same slot.
    try:
        with control(out):
            job = Job.load(out)
            if job.phase == "closed":
                return
            if job.phase == "cleanup-pending":
                spawn("resume", plan, slot)
            elif job.address and job.project_id and job.phase != "linking":
                spawn("resume", plan, slot)
            elif (out / "cancel").exists():
                spawn("resume", plan, slot)
            else:
                (out / "notice").write_text("Setup stopped. Cancel this slot to release its resources.")
    except (FileNotFoundError, RuntimeError):
        # No receipt yet, or the current worker still owns the slot.
        return


def resume(out):
    job = Job.load(out)
    if job.phase == "closed":
        return
    if (job.phase != "cleanup-pending" and not (out / "cancel").exists()
            and datetime.now(UTC) < datetime.fromisoformat(job.expires)):
        serve(job, out)
    job.close(out)
    (out / "error").unlink(missing_ok=True)


def describe(out):
    status = {"phase": "preparing"}
    if (out / "job.json").exists():
        job = Job.load(out)
        status.update(phase=job.phase, outcome=job.outcome, environmentId=job.environment,
                      projectId=job.project_id, threadId=job.thread, expires=job.expires)
    for name in ("notice", "error"):
        try:
            status[name] = (out / name).read_text()
        except FileNotFoundError:
            pass
    if status.get("error") and status["phase"] == "preparing":
        status["phase"] = "failed"
    return status


def bind_agents(plan, config):
    # A later start for a different slot must not silently change the package.
    directory = JOBS / ".agent-bindings"
    JOBS.mkdir(mode=0o700, parents=True, exist_ok=True)
    binding = directory / plan
    fingerprint = config.name if config else "disabled"
    with _locked(directory):
        if binding.exists():
            if binding.read_text() != fingerprint:
                raise ValueError("Agent configuration changed for this plan. Check existing slots before starting a new plan.")
        else:
            binding.write_text(fingerprint)


def handle(action, plan, data, args):
    slots = args.get("slots", list(range(1, len(data["packages"]) + 1)))
    if not slots or any(type(i) is not int or not 1 <= i <= len(data["packages"]) for i in slots):
        raise ValueError("Invalid slot selection.")
    if action == "image" and len(slots) != 1:
        raise ValueError("Select one image destination.")
    if action == "start":
        with tempfile.TemporaryDirectory() as scratch:
            archive = boat_agents.snapshot()
            config = None
            if archive is not None:
                config = Path(scratch) / hashlib.sha256(archive).hexdigest()
                config.write_bytes(archive)
            bind_agents(plan, config)
            for slot in slots:
                start(plan, slot, config)
        return dict(plan=plan, packages=[dict(slot=i, **describe(receipt(plan, i))) for i in slots])
    results = []
    for slot in slots:
        out = receipt(plan, slot)
        if action in ("finish", "cancel"):
            status = describe(out)
            if status["phase"] != "closed" and not status.get("error"):
                (out / action).touch()
        elif action == "image":
            job = Job.load(out)
            if job.phase in {"closed", "cleanup-pending"}:
                raise RuntimeError("The VM has already been released.")
            current = job.current()
            if not current:
                raise RuntimeError("The native delegate has not started yet.")
            job.thread = current["threadId"]
            return guest_rpc(job, action="image", threadId=job.thread, paths=args["paths"],
                             message=args.get("message", ""), delivery=args.get("delivery", "queue"))
        elif action != "status":
            raise ValueError("Invalid operation.")
        if (out / "job.json").exists():
            recover(out, plan, slot)
        results.append(dict(slot=slot, **describe(out)))
    return dict(plan=plan, packages=results)


if __name__ == "__main__":
    os.umask(0o077)
    action, plan = sys.argv[1:3]
    try:
        data = load(plan)
        if action in {"worker", "resume"}:
            slot = int(sys.argv[3])
            out = receipt(plan, slot)
            with control(out):
                try:
                    if action == "resume":
                        resume(out)
                    else:
                        worker(plan, slot, data, out, *sys.argv[4:])
                except Exception as error:
                    (out / "error").write_text(str(error)[:500])
        else:
            print(json.dumps(handle(action, plan, data, json.load(sys.stdin))))
    except (RuntimeError, ValueError, KeyError, OSError) as error:
        print(json.dumps({"error": str(error)[:400]}))
