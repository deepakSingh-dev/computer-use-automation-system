"""
DEV TOOL -- not part of the deliverable's demo path.

Hand-builds a CapabilityArtifact structurally identical to what the recorder
would produce from a real discovery run on the "open_subaccount" flow, so the
replay engine, locator resolution, error taxonomy, and escalation/CDP handoff
can all be exercised and debugged against the real running app WITHOUT
spending LLM calls. Once a real discovery run is available, scripts/run_replay.py
is used against the recorder's actual output instead -- this file is only
scaffolding to de-risk that engine before it matters.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from artifact.schema import (
    CapabilityArtifact, InputParameter, LocatorCandidate, LocatorSpec, OutputField,
    Provenance, SecretRef, Step, Checkpoint,
)
from scripts import capability_config as cfg


def _loc(*cands) -> LocatorSpec:
    return LocatorSpec(candidates=[LocatorCandidate(**c) for c in cands])


def build_dev_artifact() -> CapabilityArtifact:
    steps = [
        Step(step_id="s0", action="navigate", url_template=cfg.START_URL),
        Step(step_id="s1", action="type",
             locator=_loc({"strategy": "label", "label": "Operator ID", "confidence": 0.85}),
             value=SecretRef(env_var=cfg.SECRET_ENV_MAP["operator_username"])),
        Step(step_id="s2", action="type",
             locator=_loc({"strategy": "label", "label": "Password", "confidence": 0.85}),
             value=SecretRef(env_var=cfg.SECRET_ENV_MAP["operator_password"])),
        Step(step_id="s3", action="click",
             locator=_loc({"strategy": "role_name", "role": "button", "name": "Sign On", "confidence": 0.9})),
        Step(step_id="s4", action="type",
             locator=_loc({"strategy": "label", "label": "Member ID", "confidence": 0.85}),
             value="{{member_id}}"),
        Step(step_id="s5", action="click",
             locator=_loc({"strategy": "role_name", "role": "button", "name": "Submit", "confidence": 0.9})),
        Step(step_id="s6", action="click",
             locator=_loc({"strategy": "text", "text": "Open New Sub-Account", "confidence": 0.75})),
        Step(step_id="s7", action="select",
             locator=_loc({"strategy": "label", "label": "Account Type", "confidence": 0.85}),
             value="{{account_type}}"),
        Step(step_id="s8", action="type",
             locator=_loc({"strategy": "label", "label": "Initial Deposit ($)", "confidence": 0.85}),
             value="{{deposit_amount}}"),
        Step(step_id="s9", action="click",
             locator=_loc({"strategy": "role_name", "role": "button", "name": "Continue", "confidence": 0.9})),
        Step(step_id="s10", action="click", risk_level="risky", requires_confirmation=True,
             locator=_loc({"strategy": "role_name", "role": "button", "name": "Confirm and Open Account", "confidence": 0.9})),
        Step(step_id="s11", action="extract",
             locator=_loc({"strategy": "css_id", "id": "confirmation-number", "confidence": 0.8},
                          {"strategy": "text", "text": "SA-", "confidence": 0.5})),
    ]
    outputs = [OutputField(
        name="confirmation_number",
        locator=_loc({"strategy": "css_id", "id": "confirmation-number", "confidence": 0.8},
                     {"strategy": "text", "text": "SA-", "confidence": 0.5}),
    )]
    checkpoints = [
        Checkpoint(name="final_url", type="url_matches",
                   pattern=cfg.APP_BASE_URL + "/members/{{member_id}}"),
        Checkpoint(name="confirmation_text", type="text_visible", pattern="Sub-Account Opened"),
    ]
    artifact = CapabilityArtifact(
        artifact_id="cap_devsmoke0001",
        name="open_subaccount",
        version="0.0.1-dev",
        description="[DEV SMOKE TEST -- hand-built, not from a real discovery run]",
        target={"app_id": "meridian-core", "base_url": cfg.APP_BASE_URL, "vendor_product": "meridian-core"},
        provenance=Provenance(discovery_run_id="dev-handwritten", created_at="1970-01-01T00:00:00Z", model="none"),
        input_parameters=[
            InputParameter(name="member_id", type="string", required=True, example="55021"),
            InputParameter(name="account_type", type="string", required=True, example="Savings"),
            InputParameter(name="deposit_amount", type="number", required=True, example="150.00"),
        ],
        required_secrets=sorted(cfg.SECRET_ENV_MAP.values()),
        steps=steps,
        outputs=outputs,
        success_checkpoints=checkpoints,
        error_taxonomy=cfg.error_taxonomy(),
        allowlist=cfg.allowlist(),
    )
    return artifact


if __name__ == "__main__":
    artifact = build_dev_artifact()
    out = "artifacts/_dev_smoke_artifact.json"
    os.makedirs("artifacts", exist_ok=True)
    with open(out, "w") as f:
        json.dump(json.loads(artifact.model_dump_json()), f, indent=2)
    print(f"wrote {out}")
