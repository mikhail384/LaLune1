"""Read-only, bounded view of the local panel's *safe* component queue.

Bundled into the existing panel-install SSH session; this file is never served
or installed as a privileged helper. No external URL, DNS lookup or redirects.
"""
import http.client
import json
from pathlib import Path
import re
import sys
import time

PATH = "/api/host/bootstrap-status"
MARK = "LALUNE_COMPONENTS|1|"
CORES = frozenset(("RoVS", "ToTS", "MRTT", "CSQTTR", "Jorey", "CSQTT", "qWDTT", "MDTT", "Soar"))
STATES = frozenset(("queued", "running", "done", "error", "unconfigured", "retained", "needs_setup"))
JOBS = frozenset(("idle", "running", "done", "needs_setup", "partial", "error"))
SERVICES = frozenset(("active", "present", "absent", "unknown", "not_checked", "not_specified"))


def snapshot(port, token, connection=http.client.HTTPConnection):
    if not (1 <= port <= 65535 and re.fullmatch(r"[a-zA-Z0-9_-]{24,}", token)):
        return None
    conn = connection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", PATH, headers={"Authorization": "Bearer " + token})
        reply = conn.getresponse()
        if reply.status != 200:
            return None  # Older bundles: don't fall back to /settings or raw install results.
        body = reply.read(32769)
        if len(body) > 32768:
            return None
        obj = json.loads(body)
        if (not isinstance(obj, dict) or type(obj.get("schema")) is not int or obj["schema"] != 1
                or obj.get("mode") != "bootstrap" or obj.get("state") not in JOBS):
            return None
        if not isinstance(obj.get("items"), list) or len(obj["items"]) > 32:
            return None
        items, seen = [], set()
        for row in obj["items"]:
            if not isinstance(row, dict):
                continue
            core, status = row.get("protocol"), row.get("state")
            if core not in CORES or core in seen or status not in STATES:
                continue
            seen.add(core)
            service = row.get("service") if row.get("service") in SERVICES else "unknown"
            confirmed = status == "done" and row.get("management") == "confirmed"
            items.append([core, status, service, confirmed])
        return {"job": obj["state"], "items": items}
    finally:
        conn.close()


def observe(port, token, probe=snapshot, pause=time.sleep, report=print):
    previous = None
    # Don't hold a successful installation open for a long-running core job.
    for attempt in range(6):
        try:
            status = probe(port, token)
        except (OSError, ValueError, TypeError, RecursionError, http.client.HTTPException):
            status = None
        if status is None:
            report(MARK + '{"job":"unavailable","items":[]}', flush=True)
            return
        if previous != status:
            report(MARK + json.dumps(status, ensure_ascii=True, separators=(",", ":")), flush=True)
        if status["job"] != "running" or attempt == 5:
            return
        previous = status
        pause(3)


if __name__ == "__main__":
    try:
        token = next(line.partition("=")[2] for line in Path("/etc/lalune-panel/server.env").read_text().splitlines()
                     if line.startswith("PANEL_TOKEN="))
        observe(int(sys.argv[1]), token)
    except (OSError, UnicodeError, StopIteration, ValueError, IndexError):
        print(MARK + '{"job":"unavailable","items":[]}', flush=True)
