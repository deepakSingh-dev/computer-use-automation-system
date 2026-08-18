"""
The recorder turns a raw discovery trace into a CapabilityArtifact.

Deliberately NOT the model's job. Two things the model is bad at (or simply
shouldn't be trusted with) are handled here by plain code instead:

  1. Parameterization: which literal values in the trace are "inputs" the
     artifact should accept later, vs. fixed values. Rather than asking the
     model to self-report this (unreliable), the operator running discovery
     supplies an explicit mapping (--param name=value) and this module does
     an exact-match substitution over the recorded trace. Deterministic,
     auditable, and trivially correct.
  2. Locator selection: the model only ever names *which* element to act on
     (a ref); the actual durable LocatorSpec was already derived at the
     moment of the action (common/surface.py.derive_locator_candidates), from
     the element's real DOM attributes -- not from anything the model said.

Error taxonomy (business outcomes / recoverable conditions / hard failures)
is NOT derived from the discovery trace either -- a single happy-path run
never sees those states. It's authored here as reviewer/domain knowledge
when a capability is built, the same way a human would annotate a recording.
See REPORT.md "Determinism & error handling" for why this is the right seam.
"""
from __future__ import annotations

from artifact.schema import (
    AllowlistSpec, CapabilityArtifact, Checkpoint, ErrorPattern, InputParameter,
    LocatorCandidate, LocatorSpec, OutcomeDetector, OutputField, Provenance,
    SecretRef, Step, TargetSpec, new_artifact_id, now_iso,
)
from agent.discovery import DiscoveryResult, TraceStep
from safety.policy import classify_risk


def _literal_to_param_token(value: str, params: dict[str, str]) -> tuple[str, str | None]:
    """Return (templated_string, param_name_used_or_None)."""
    for pname, pval in params.items():
        if value == pval:
            return f"{{{{{pname}}}}}", pname
    return value, None


def _infer_type(value: str) -> str:
    try:
        float(value)
        return "number"
    except (TypeError, ValueError):
        return "string"


def build_artifact(
    *,
    discovery: DiscoveryResult,
    capability_name: str,
    description: str,
    app_id: str,
    base_url: str,
    params: dict[str, str],
    secret_params: dict[str, str],  # env_var_name -> literal value used during discovery
    allowlist: AllowlistSpec,
    error_taxonomy: list[ErrorPattern] | None = None,
    vendor_product: str | None = None,
) -> CapabilityArtifact:
    if not discovery.success:
        raise ValueError("refusing to build an artifact from a failed discovery run")

    input_parameters = [
        InputParameter(name=n, type=_infer_type(v), required=True, example=v)
        for n, v in params.items()
    ]

    steps: list[Step] = []
    outputs: list[OutputField] = []
    used_params: set[str] = set()

    for ts in discovery.trace:  # type: TraceStep
        step_id = f"s{ts.index}"
        locator = None
        if ts.locator_candidates:
            locator = LocatorSpec(candidates=[LocatorCandidate(**c) for c in ts.locator_candidates])

        primary_name = ""
        if locator and locator.primary:
            primary_name = locator.primary.name or locator.primary.label or locator.primary.text or ""

        if ts.tool_name == "navigate":
            steps.append(Step(
                step_id=step_id, action="navigate", description="initial navigation to entry point",
                url_template=_canonicalize_url(ts.tool_input.get("url", ""), params), risk_level="safe",
            ))

        elif ts.tool_name == "click":
            risk = classify_risk(primary_name, "click")
            steps.append(Step(
                step_id=step_id, action="click", description=ts.tool_input.get("reason", ""),
                locator=locator, risk_level=risk, requires_confirmation=(risk == "risky"),
            ))

        elif ts.tool_name == "type_text":
            raw_value = ts.tool_input.get("text", "")
            if raw_value in secret_params.values():
                env_var = next(k for k, v in secret_params.items() if v == raw_value)
                value: object = SecretRef(env_var=env_var)
            else:
                templated, used = _literal_to_param_token(raw_value, params)
                if used:
                    used_params.add(used)
                value = templated
            steps.append(Step(
                step_id=step_id, action="type", description=ts.tool_input.get("reason", ""),
                locator=locator, value=value, risk_level="safe",
            ))

        elif ts.tool_name == "select_option":
            raw_value = ts.tool_input.get("value", "")
            templated, used = _literal_to_param_token(raw_value, params)
            if used:
                used_params.add(used)
            steps.append(Step(
                step_id=step_id, action="select", description=ts.tool_input.get("reason", ""),
                locator=locator, value=templated, risk_level="safe",
            ))

        elif ts.tool_name == "extract":
            out_name = ts.tool_input.get("output_name", f"output_{ts.index}")
            outputs.append(OutputField(name=out_name, type="string", locator=locator, extraction="text"))
            steps.append(Step(
                step_id=step_id, action="extract", description=ts.tool_input.get("reason", ""),
                locator=locator, risk_level="safe",
            ))

    # Only keep input_parameters that were actually consumed by a step (extras
    # in the --param map, e.g. helper values, don't pollute the public contract).
    input_parameters = [p for p in input_parameters if p.name in used_params]

    success_checkpoints = [
        Checkpoint(name="final_url", type="url_matches", pattern=_canonicalize_url(discovery.final_url, params))
    ]
    if discovery.checkpoint_text:
        success_checkpoints.append(
            Checkpoint(name="confirmation_text", type="text_visible", pattern=discovery.checkpoint_text)
        )

    artifact = CapabilityArtifact(
        artifact_id=new_artifact_id(),
        name=capability_name,
        version="1.0.0",
        description=description,
        target=TargetSpec(app_id=app_id, base_url=base_url, vendor_product=vendor_product),
        provenance=Provenance(discovery_run_id=discovery.run_id, created_at=now_iso(),
                               model="claude-sonnet-4-5", notes=discovery.summary),
        approval_state="draft",
        input_parameters=input_parameters,
        required_secrets=sorted(set(secret_params.keys())),
        steps=steps,
        outputs=outputs,
        success_checkpoints=success_checkpoints,
        error_taxonomy=error_taxonomy or [],
        allowlist=allowlist,
    )
    return artifact


def _canonicalize_url(url: str, params: dict[str, str]) -> str:
    """Replace literal parameter values that appear as URL path segments with
    their {{param}} token, so the checkpoint (and future route matching)
    generalizes across invocations instead of pinning one concrete URL."""
    out = url
    for name, val in params.items():
        if val and f"/{val}" in out:
            out = out.replace(f"/{val}", f"/{{{{{name}}}}}")
    return out
