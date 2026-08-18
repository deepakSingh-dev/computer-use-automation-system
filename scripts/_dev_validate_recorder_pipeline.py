"""
DEV TOOL -- not part of the deliverable's demo path.

This is NOT the required "genuine LLM-driven run" -- the action sequence
below is scripted, not chosen by a model. Its purpose is narrower: exercise
the REAL code path (common.surface.derive_locator_candidates,
agent.discovery._execute_tool, agent.recorder.build_artifact) end-to-end
against the real running app, so any bug in the recorder/artifact-assembly
logic surfaces here rather than after a person spends real API budget
running scripts/run_discovery.py for real.

If this script produces a valid, replayable artifact, the only untested
piece left for the real run is the model's tool-use choices themselves --
everything downstream of "the model picked ref X" is already proven.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from playwright.sync_api import sync_playwright

from agent.discovery import DiscoveryResult, TraceStep, _execute_tool
from agent.recorder import build_artifact
from common.evidence import EvidenceWriter, new_run_id
from common.surface import PlaywrightSurface
from replay.engine import replay
from safety.policy import AllowlistPolicy, PolicyGuard
from scripts import capability_config as cfg


def find_ref(obs, *, label=None, name=None, role=None, text_contains=None):
    for e in obs.elements:
        if label and e.label != label:
            continue
        if name and e.name != name:
            continue
        if role and e.role != role:
            continue
        if text_contains and text_contains not in (e.text or ""):
            continue
        return e.ref
    raise AssertionError(f"no element found for label={label} name={name} role={role} text_contains={text_contains}")


def main():
    run_id = new_run_id("scripted")
    ev = EvidenceWriter("discovery", run_id)  # reuse the same evidence shape as a real discovery run
    allow = AllowlistPolicy(
        allowed_domains=cfg.allowlist().allowed_domains,
        allowed_route_prefixes=cfg.allowlist().allowed_route_prefixes,
        allowed_actions=list(cfg.allowlist().allowed_actions),
    )
    trace: list[TraceStep] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_context().new_page()
        guard = PolicyGuard(allow)
        surface = PlaywrightSurface(page, policy_guard=guard)

        surface.navigate(cfg.START_URL)
        trace.append(TraceStep(0, "navigate", {"url": cfg.START_URL}, [], "", cfg.START_URL))

        def step(i, name, tin):
            _, ts = _execute_tool(surface, ev, name, tin, i)
            trace.append(ts)

        obs = surface.observe()
        step(1, "type_text", {"ref": find_ref(obs, label="Operator ID"), "text": cfg.OPERATOR_USERNAME, "reason": "sign in"})
        obs = surface.observe()
        step(2, "type_text", {"ref": find_ref(obs, label="Password"), "text": cfg.OPERATOR_PASSWORD, "reason": "sign in"})
        obs = surface.observe()
        step(3, "click", {"ref": find_ref(obs, role="button", name="Sign On"), "reason": "submit login"})

        obs = surface.observe()
        step(4, "type_text", {"ref": find_ref(obs, label="Member ID"), "text": cfg.DEFAULT_MEMBER_ID, "reason": "search member"})
        obs = surface.observe()
        step(5, "click", {"ref": find_ref(obs, role="button", name="Submit"), "reason": "submit search"})

        obs = surface.observe()
        step(6, "click", {"ref": find_ref(obs, text_contains="Open New Sub-Account"), "reason": "open new subaccount"})

        obs = surface.observe()
        step(7, "select_option", {"ref": find_ref(obs, label="Account Type"), "value": cfg.DEFAULT_ACCOUNT_TYPE, "reason": "pick account type"})
        obs = surface.observe()
        step(8, "type_text", {"ref": find_ref(obs, label="Initial Deposit ($)"), "text": cfg.DEFAULT_DEPOSIT, "reason": "enter deposit"})
        obs = surface.observe()
        step(9, "click", {"ref": find_ref(obs, role="button", name="Continue"), "reason": "continue to confirmation"})

        obs = surface.observe()
        step(10, "click", {"ref": find_ref(obs, role="button", name="Confirm and Open Account"), "reason": "confirm"})

        obs = surface.observe()
        confirmation_ref = next(e.ref for e in obs.elements if e.elem_id == "confirmation-number")
        step(11, "extract", {"ref": confirmation_ref, "output_name": "confirmation_number", "reason": "capture confirmation number"})

        final_url = page.url
        browser.close()

    result = DiscoveryResult(
        success=True, summary="[scripted validation run]", checkpoint_text="Sub-Account Opened",
        trace=trace, run_id=run_id, evidence_dir=str(ev.dir), final_url=final_url,
    )
    ev.write_result({"success": True, "summary": result.summary, "final_url": final_url, "n_steps": len(trace)})

    artifact = build_artifact(
        discovery=result,
        capability_name="open_subaccount",
        description="[SCRIPTED VALIDATION] Look up a member and open a new sub-account.",
        app_id="meridian-core", vendor_product="meridian-core", base_url=cfg.APP_BASE_URL,
        params=cfg.PARAMS,
        secret_params={cfg.SECRET_ENV_MAP[k]: v for k, v in cfg.SECRET_PARAMS.items()},
        allowlist=cfg.allowlist(), error_taxonomy=cfg.error_taxonomy(),
    )
    out_path = "artifacts/_dev_recorder_validation.json"
    os.makedirs("artifacts", exist_ok=True)
    with open(out_path, "w") as f:
        json.dump(json.loads(artifact.model_dump_json()), f, indent=2)

    print(f"Built artifact via the REAL recorder pipeline: {out_path}")
    print(f"  steps={len(artifact.steps)} outputs={[o.name for o in artifact.outputs]} "
          f"input_parameters={[p.name for p in artifact.input_parameters]} risk_level={artifact.risk_level}")

    # Now replay THIS artifact for real, end to end, to prove the whole chain works.
    os.environ[cfg.SECRET_ENV_MAP["operator_username"]] = cfg.OPERATOR_USERNAME
    os.environ[cfg.SECRET_ENV_MAP["operator_password"]] = cfg.OPERATOR_PASSWORD
    artifact.approval_state = "approved"
    replay_result = replay(artifact, {"member_id": "10042", "account_type": "Money Market", "deposit_amount": "60.00"})
    print(f"\nReplay of the recorder-produced artifact: status={replay_result.status} outputs={replay_result.outputs}")
    assert replay_result.status == "SUCCESS", f"unexpected replay status: {replay_result.status} / {replay_result.failure}"
    print("VALIDATION PASSED: recorder output is directly replayable.")


if __name__ == "__main__":
    main()
