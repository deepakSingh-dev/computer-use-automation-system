"""
Redaction tests that exercise the CALL SITES, not just the pure function.

The pre-existing tests in test_policy.py only checked redact() in isolation on
flat strings, which is why three real leaks shipped: EvidenceWriter.log() only
redacted top-level strings (so a replay's `params` dict went to disk in the
clear), escalation/queue.py never called redact() at all, and scrub() raised
NameError on any dict or list -- meaning the discovery agent crashed on its
first tool call. A function being correct is not the same as it being reached.
"""
import json

import pytest

from common.evidence import EvidenceWriter, new_run_id, scrub
from escalation import queue as escalation_queue
from safety.policy import redact_deep


@pytest.fixture(autouse=True)
def isolated_queue(tmp_path, monkeypatch):
    """raise_intervention() writes to the real evidence/escalation_queue, so
    without this the suite drops fake pending interventions into the operator's
    live queue -- which is exactly as confusing as it sounds."""
    monkeypatch.setattr(escalation_queue, "QUEUE_DIR", tmp_path)


def _read_log(ev: EvidenceWriter) -> str:
    return (ev.dir / "log.jsonl").read_text()


def test_log_redacts_nested_dict_values():
    """The run_start event logs params as a nested dict -- the original
    top-level-only pass let member IDs straight through."""
    ev = EvidenceWriter("_test", new_run_id("redaction"))
    ev.log("run_start", params={"member_id": "55021", "account_type": "Savings"})
    content = _read_log(ev)
    assert "55021" not in content
    assert "55###" in content
    assert "Savings" in content  # non-sensitive values survive


def test_log_redacts_inside_lists_of_dicts():
    ev = EvidenceWriter("_test", new_run_id("redaction"))
    ev.log("step_trace", steps=[{"note": "member 99999 restricted"}])
    assert "99999" not in _read_log(ev)


def test_log_masks_secret_named_field_at_any_depth():
    ev = EvidenceWriter("_test", new_run_id("redaction"))
    ev.log("login", credentials={"password": "demo-pass"})
    content = _read_log(ev)
    assert "demo-pass" not in content
    assert "***REDACTED***" in content


def test_secret_key_masks_whole_subtree():
    out = redact_deep({"api_key": {"nested": "sk-live-abc"}})
    assert out == {"api_key": "***REDACTED***"}


def test_scrub_handles_dicts_and_lists():
    """scrub() referenced an undefined `_scrub`, so it raised NameError on any
    structure -- which is every real call: log(secret_values=...) passes a dict
    and the discovery transcript scrubber passes a list of messages."""
    messages = [{"role": "user", "content": [{"text": "password is demo-pass"}]}]
    out = scrub(messages, ["demo-pass"])
    assert "demo-pass" not in json.dumps(out)
    assert "***REDACTED***" in json.dumps(out)


def test_log_scrubs_secret_literals_in_nested_payloads():
    ev = EvidenceWriter("_test", new_run_id("redaction"))
    ev.log("tool_call", tool="type_text", input={"text": "demo-pass"},
           secret_values=["demo-pass"])
    assert "demo-pass" not in _read_log(ev)


def test_writer_level_secrets_apply_to_every_call():
    """The run_start event embeds credentials in the goal text and never passed
    secret_values -- so per-call secrets were the wrong shape for the job."""
    ev = EvidenceWriter("_test", new_run_id("redaction"), secret_values=["demo-pass"])
    ev.log("run_start", goal="Sign in. Operator ID: operator1  Password: demo-pass")
    ev.log("tool_error", error="failed typing demo-pass into field")
    content = _read_log(ev)
    assert "demo-pass" not in content
    assert content.count("***REDACTED***") == 2


def test_intervention_request_redacts_live_page_text():
    """The queue file persists scraped page text past the life of the run."""
    req_id = escalation_queue.raise_intervention(
        run_id="r1", capability="open_subaccount", step_id="s7",
        reason="restricted: member 99999 flagged",
        screenshot_path="/tmp/shot.png",
        page_text_snippet="Member 55021 -- balance 1234567 -- RESTRICTED",
        cdp_endpoint="http://127.0.0.1:9222",
    )
    raw = json.dumps(escalation_queue.get(req_id))
    assert "99999" not in raw
    assert "55021" not in raw
    assert "1234567" not in raw
    assert "RESTRICTED" in raw  # the operator still needs the actual signal


def test_discovery_transcript_masks_account_numbers():
    """transcript.json is the raw model transcript -- scrub_messages() only
    substring-replaces known secret literals, so a member ID the model wrote
    into its own reasoning text ("I need to look up member 55021") reached
    disk unmasked until the digit-run pass was applied there too."""
    from safety.policy import redact_deep

    messages = [{"role": "assistant", "content": [
        {"type": "text", "text": "Now I need to look up member 55021."},
    ]}]
    out = redact_deep(messages)
    assert "55021" not in json.dumps(out)
    assert "55###" in json.dumps(out)


def test_resolution_notes_are_redacted():
    req_id = escalation_queue.raise_intervention(
        run_id="r2", capability="open_subaccount", step_id="s7", reason="x",
        screenshot_path="/tmp/s.png", page_text_snippet="", cdp_endpoint="http://127.0.0.1:9222",
    )
    escalation_queue.resolve(req_id, "Override granted on /members/99999/new-subaccount")
    assert "99999" not in json.dumps(escalation_queue.get(req_id))
