"""
Structured, append-only evidence logging.

Every run (discovery or replay) gets its own directory under /evidence with:
  - log.jsonl        one JSON object per event (step taken, decision, error,
                      escalation, resolution) -- the primary debugging signal
  - screenshots/      PNG captured at key points (always on failure/escalation)
  - result.json       final structured result (written once, at the end)

Discovery additionally writes a raw transcript.json (see agent/discovery.py)
which is intentionally a SEPARATE file from the artifact -- the assignment
calls this out explicitly (artifact must be "decoupled from the raw model
transcript"). The artifact is a cleaned, durable capability description; the
transcript is a raw audit log of what the model actually said and did.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

from safety.policy import redact_deep

EVIDENCE_ROOT = Path(__file__).resolve().parent.parent / "evidence"


def scrub(obj, secret_values: list[str]):
    """Recursively replace any exact occurrence of a known secret literal
    (e.g. the demo password typed during discovery) with a redaction marker,
    regardless of what field it's stored under. Belt-and-suspenders on top
    of the field-name-based redact() in safety/policy.py."""
    if isinstance(obj, str):
        out = obj
        for s in secret_values:
            if s:
                out = out.replace(s, "***REDACTED***")
        return out
    if isinstance(obj, dict):
        return {k: scrub(v, secret_values) for k, v in obj.items()}
    if isinstance(obj, list):
        return [scrub(v, secret_values) for v in obj]
    return obj


def new_run_id(prefix: str) -> str:
    return f"{prefix}_{int(time.time())}_{uuid.uuid4().hex[:6]}"


class EvidenceWriter:
    def __init__(self, run_type: str, run_id: str, secret_values: list[str] | None = None):
        """secret_values are scrubbed from EVERY log line for the life of the
        run. Passing them per-call was the original design and it leaked: the
        run_start event logs the goal text, which embeds the operator
        credentials, and that one call site simply forgot. Secrets shouldn't be
        something each caller has to remember -- same argument as PolicyGuard
        living inside Surface rather than in every caller's code path."""
        self.run_type = run_type
        self.run_id = run_id
        self.secret_values = list(secret_values or [])
        self.dir = EVIDENCE_ROOT / run_type / run_id
        self.screenshots_dir = self.dir / "screenshots"
        self.screenshots_dir.mkdir(parents=True, exist_ok=True)
        self._log_path = self.dir / "log.jsonl"

    def screenshot_path(self, label: str) -> str:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in label)
        return str(self.screenshots_dir / f"{int(time.time()*1000)}_{safe}.png")

    def log(self, event: str, secret_values: list[str] | None = None, **fields):
        redacted_fields = {k: redact_deep(v, field_name=k) for k, v in fields.items()}
        all_secrets = self.secret_values + list(secret_values or [])
        if all_secrets:
            redacted_fields = scrub(redacted_fields, all_secrets)
        rec = {"ts": time.time(), "event": event, **redacted_fields}
        with open(self._log_path, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")

    def write_result(self, result: dict):
        with open(self.dir / "result.json", "w") as f:
            json.dump(result, f, indent=2, default=str)

    def write_json(self, filename: str, data) -> str:
        p = self.dir / filename
        with open(p, "w") as f:
            json.dump(data, f, indent=2, default=str)
        return str(p)
