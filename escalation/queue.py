"""
Human-in-the-loop escalation & handoff.

The core idea: automation and a human operator take turns controlling the
SAME live browser session -- never a fresh one -- via Chrome DevTools
Protocol (CDP). The replay/discovery process launches Chromium with a CDP
port open; when it needs to escalate, it:

  1. writes an IntervationRequest (context: which capability, which step,
     why, a screenshot, and the CDP endpoint of the live session) to a
     file-based queue,
  2. sets control_state = HUMAN,
  3. blocks, polling the request file for a resolution.

A human (or, in this repo's demo/CI path, `scripts/operator_cli.py handle`,
which performs the exact same kind of actions a person would) connects to
that SAME session with `chromium.connect_over_cdp(...)`, does whatever the
automation couldn't, and calls `resolve()` with a note describing what they
did. The waiting process then sets control_state = AGENT and resumes.

This is intentionally file-based rather than a queueing service -- there's
exactly one intervention in flight per run, and a real deployment would swap
this module for a proper queue/DB without touching anything else (replay
engine, artifact schema) because the interface (raise / poll / resolve)
stays the same. That trade-off is discussed in REPORT.md "Cuts".
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Optional

from safety.policy import redact

QUEUE_DIR = Path(__file__).resolve().parent.parent / "evidence" / "escalation_queue"
QUEUE_DIR.mkdir(parents=True, exist_ok=True)


def _path(request_id: str) -> Path:
    return QUEUE_DIR / f"{request_id}.json"


def raise_intervention(
    *, run_id: str, capability: str, step_id: str, reason: str,
    screenshot_path: str, page_text_snippet: str, cdp_endpoint: str,
) -> str:
    request_id = f"esc_{uuid.uuid4().hex[:8]}"
    # The snippet is scraped off a live account-servicing page, so it is the one
    # field here most likely to carry regulated data, and this file outlives the
    # run. Redact on the way in -- an operator needs enough context to act, not
    # a reproduction of the customer record. (The screenshot is deliberately not
    # masked: it's the evidence the human is being asked to look at.)
    payload = {
        "request_id": request_id,
        "run_id": run_id,
        "capability": capability,
        "step_id": step_id,
        "reason": redact(reason),
        "screenshot_path": screenshot_path,
        "page_text_snippet": redact(page_text_snippet[:600]),
        "cdp_endpoint": cdp_endpoint,
        "status": "PENDING",
        "created_at": time.time(),
        "control_state": "HUMAN",
        "resolution_notes": None,
        "resolved_at": None,
    }
    _path(request_id).write_text(json.dumps(payload, indent=2))
    return request_id


def get(request_id: str) -> Optional[dict]:
    p = _path(request_id)
    if not p.exists():
        return None
    return json.loads(p.read_text())


def list_pending() -> list[dict]:
    out = []
    for f in QUEUE_DIR.glob("*.json"):
        d = json.loads(f.read_text())
        if d.get("status") == "PENDING":
            out.append(d)
    return sorted(out, key=lambda d: d["created_at"])


def resolve(request_id: str, notes: str):
    p = _path(request_id)
    d = json.loads(p.read_text())
    d["status"] = "RESOLVED"
    d["control_state"] = "AGENT"
    # Operator notes routinely quote the URL or record they acted on, which is
    # how account/member identifiers get in here.
    d["resolution_notes"] = redact(notes)
    d["resolved_at"] = time.time()
    p.write_text(json.dumps(d, indent=2))


def wait_for_resolution(request_id: str, timeout_s: int = 120, poll_interval_s: float = 1.0) -> Optional[dict]:
    """Blocks the automation process while control_state == HUMAN. Returns
    the resolved request dict, or None on timeout (caller decides what that means)."""
    start = time.time()
    while time.time() - start < timeout_s:
        d = get(request_id)
        if d and d["status"] == "RESOLVED":
            return d
        time.sleep(poll_interval_s)
    return None
