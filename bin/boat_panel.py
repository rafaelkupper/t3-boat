"""Short-lived guest sessions for native project discovery and image uploads."""

import json
import re
import sys
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPException


def pairing_target(job, address):
    match = re.fullmatch(r"http://127\.0\.0\.1:(\d{1,5})", address)
    if not match or not 0 < (port := int(match[1])) < 65536:
        raise RuntimeError("Expected a private T3 tunnel.")
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", "/.well-known/t3/environment")
        with closing(connection.getresponse()) as response:
            if response.status != 200:
                raise RuntimeError("T3 did not identify the environment.")
            descriptor = json.loads(response.read(65536))
    except (HTTPException, ValueError, OSError):
        raise RuntimeError("Could not verify the tunnel's T3 environment.") from None
    finally:
        connection.close()
    if not isinstance(descriptor, dict) or descriptor.get("label") != job.name:
        raise RuntimeError("The T3 tunnel belongs to a different job.")
    actual = descriptor.get("environmentId")
    if job.environment is not None and actual != job.environment:
        raise RuntimeError("The T3 tunnel belongs to a different environment.")
    for key in [actual] if job.thread is None else [actual, job.thread]:
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9%._:-]*", key):
            raise RuntimeError("Invalid T3 pairing target.")
    return {"port": port, "environment": actual, "thread": job.thread}


@contextmanager
def session(job, expires):
    # T3 terminates open WebSockets at session expiry, even during a long turn.
    remaining = int((expires - datetime.now(UTC)).total_seconds())
    if remaining <= 0:
        raise RuntimeError("The Boat job expired before authorization.")
    try:
        issued = json.loads(job.guest("panel-session", str(remaining)))
        sid = issued["sessionId"]
        if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}", sid):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("Invalid guest session.") from None
    try:
        scopes = issued.get("scopes")
        if (
            not isinstance(scopes, list)
            or len(scopes) != 2
            or "orchestration:read" not in scopes
            or "orchestration:operate" not in scopes
        ):
            raise RuntimeError("Unexpected guest session permissions.")
        token = issued.get("token")
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,8192}", token):
            raise RuntimeError("Invalid guest authorization.")
        yield token
    finally:
        try:
            job.guest("panel-revoke", sid)
        except RuntimeError:
            print("Could not confirm revocation. The guest session expires with the job.", file=sys.stderr)


def ticket(job, address, token):
    port = pairing_target(job, address)["port"]
    with closing(HTTPConnection("127.0.0.1", port, timeout=10)) as connection:
        try:
            connection.request(
                "POST", "/api/auth/websocket-ticket", headers={"Authorization": "Bearer " + token}
            )
            with closing(connection.getresponse()) as response:
                if response.status != 200:
                    raise RuntimeError("The guest did not issue a connection ticket.")
                value = json.loads(response.read(65536))["ticket"]
        except (HTTPException, OSError, KeyError, ValueError):
            raise RuntimeError("Guest authorization failed.") from None
    if not isinstance(value, str) or not value or not value.isprintable():
        raise RuntimeError("Invalid guest connection ticket.")
    return port, value
