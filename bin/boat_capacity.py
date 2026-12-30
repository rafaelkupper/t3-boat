"""Reserve included Boat capacity across local delegate processes."""

import fcntl
import json
import math
import os
import re
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

RATES = {"small": 50, "default": 100, "large": 200}
MAX_SLOTS = 50
MAX_TTL = 86_400


def job_limit():
    value = os.getenv("T3_BOAT_MAX_JOBS", "15")
    if not re.fullmatch("[1-9][0-9]?", value) or int(value) > MAX_SLOTS:
        raise RuntimeError("T3_BOAT_MAX_JOBS must be an integer from 1 to 50.")
    return int(value)


@contextmanager
def _locked(directory):
    directory.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
        os.fsync(fd)
    finally:
        os.close(fd)


def _save(path, batch):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as file:
            json.dump(batch, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def _open_job(jobs, receipt):
    if receipt is None:
        return None
    try:
        job = json.loads((jobs / receipt / "job.json").read_bytes())
    except FileNotFoundError:
        return {}
    return None if job.get("phase") == "closed" else job


def _usage(jobs, batches, now, admitted):
    reserved = pending = hundredths = 0
    for batch in batches:
        slots = batch["slots"]
        unclaimed = batch["count"] - len(slots) if now < batch["expires"] else 0
        outstanding = unclaimed
        pending += unclaimed
        for receipt in slots.values():
            job = _open_job(jobs, receipt)
            if job is not None:
                outstanding += 1
                in_flight = batch is admitted and job.get("phase") == "allocating"
                if not job.get("sandbox") and not in_flight:
                    pending += 1
        reserved += outstanding
        hundredths += outstanding * RATES[batch["size"]] * batch["ttl"]
    return reserved, pending, (hundredths + 99) // 100


def check_limits(limits, size, pending, seconds):
    try:
        offers = [item for item in limits["machineTypes"] if item["type"] == size]
        if len(offers) != 1 or offers[0]["available"] is not True:
            raise RuntimeError(f"Boat does not offer {size} on this account right now.")
        maximum = limits["maxActiveSandboxes"]
        active = limits["activeSandboxes"]
        starts = [limits["starts"][period]["remaining"] for period in ("minute", "hour", "day")]
        if (
            any(type(n) is not int or n < 0 for n in (maximum, active, *starts))
            or min(min(maximum, job_limit()) - active, *starts) < pending
        ):
            raise RuntimeError("Insufficient Boat slots or starts for the reserved batches.")
        remaining = limits["subscriptionRemainingSeconds"]
        if (
            limits["keepGoing"]["mode"] != "fail"
            or limits["canStart"] is not True
            or type(limits["nextStartDollars"]) not in (int, float)
            or limits["nextStartDollars"] != 0
            or type(remaining) not in (int, float)
            or not math.isfinite(remaining)
            or remaining < seconds
        ):
            raise RuntimeError("Insufficient included Boat time or a paid start would be required.")
    except (KeyError, TypeError, OverflowError):
        raise RuntimeError("Incomplete Boat limits response.") from None


@contextmanager
def reserve(jobs: Path, request: dict, ttl: int, boat: Callable) -> Iterator[None]:
    """Claim one slot after its private receipt directory has been created."""
    key, plan, receipt = request["batch"], request["plan"], request["receipt"]
    size, count, slot = request["size"], request["count"], request["slot"]
    limit = job_limit()
    if (
        not all(isinstance(v, str) and re.fullmatch("[a-f0-9]{32}", v) for v in (key, receipt))
        or not isinstance(plan, str) or not re.fullmatch("[a-f0-9]{64}", plan)
        or type(count) is not int or type(slot) is not int or not 1 <= slot <= count <= limit
        or type(ttl) is not int or not 1 <= ttl <= MAX_TTL
        or not isinstance(size, str) or size not in RATES
        or request.get("base") is not None and not isinstance(request["base"], str)
    ):
        raise RuntimeError("Invalid Boat batch, slot, size or lifetime.")
    binding = dict(plan=plan, count=count, size=size, ttl=ttl, base=request.get("base"))
    directory = jobs / ".capacity"
    path = directory / f"{key}.json"
    with _locked(directory):
        batches = {p.stem: json.loads(p.read_bytes()) for p in directory.iterdir() if p.suffix == ".json"}
        now = time.time()
        if key not in batches:
            batches[key] = dict(binding, expires=now + ttl, slots={})
        batch = batches[key]
        if any(batch[k] != v for k, v in binding.items()):
            raise RuntimeError("Boat batch plan or source commit changed.")
        if str(slot) in batch["slots"]:
            raise RuntimeError("Boat batch slot was already claimed.")
        if now >= batch["expires"]:
            raise RuntimeError("Boat batch expired.")
        reserved, pending, seconds = _usage(jobs, batches.values(), now, batch)
        if reserved > limit:
            raise RuntimeError(f"Boat reservations exceed {limit} slots.")
        try:
            check_limits(boat("limits", "--all"), size, pending, seconds)
        except RuntimeError:
            if batch["slots"]:
                batch["slots"][str(slot)] = None
                _save(path, batch)
            raise
        if time.time() >= batch["expires"]:
            raise RuntimeError("Boat batch expired.")
        batch["slots"][str(slot)] = receipt
        _save(path, batch)

    yield

    _release_after_cleanup(directory, path, slot)


def _release_after_cleanup(directory, path, slot):
    with _locked(directory):
        batch = json.loads(path.read_bytes())
        batch["slots"][str(slot)] = None
        _save(path, batch)
