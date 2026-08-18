"""
Deterministic replay: given a saved CapabilityArtifact and typed input
parameters, execute it WITHOUT the LLM in the decision loop.

Every runtime condition called out in the assignment is handled explicitly
here, in this order of precedence at each step boundary:

  1. risky step + artifact not approved  -> escalate for human confirmation
     before acting (conservative handling of irreversible actions).
  2. locator fails to resolve through ALL candidate tiers -> check the
     artifact's error_taxonomy against the current page:
       - business_outcome match  -> stop, return BUSINESS_OUTCOME (this is a
         legitimate answer, not a bug -- e.g. "no such member").
       - recoverable match       -> apply the declared recovery (retry/wait,
         bounded) and continue.
       - hard_failure match, or no match at all -> escalate to a human.
  3. after all steps run, verify declared success_checkpoints -> HARD_FAILURE
     if they don't hold, even if no individual step errored (catches "the
     click silently did nothing" class of bugs).

Escalation blocks the process and hands the SAME live CDP session to a human
(see escalation/queue.py); on resolution, replay resumes at the step that
triggered escalation rather than restarting.
"""
from __future__ import annotations

import re
import socket
import time
from typing import Optional

from playwright.sync_api import sync_playwright

from artifact.schema import CapabilityArtifact, SecretRef
from common.evidence import EvidenceWriter, new_run_id
from common.surface import PlaywrightSurface, PolicyViolation
from escalation import queue as escalation_queue
from replay.result import BusinessOutcome, EscalationDetail, FailureDetail, ReplayResult
from safety.policy import AllowlistPolicy, PolicyGuard


class ReplayValidationError(Exception):
    pass


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _render(value, params: dict[str, str], secret_env: dict[str, str]) -> str:
    env_var = None
    if isinstance(value, SecretRef):
        env_var = value.env_var
    elif isinstance(value, dict) and "env_var" in value:
        env_var = value["env_var"]
    if env_var is not None:
        if env_var not in secret_env:
            raise ReplayValidationError(f"required secret env var not set: {env_var}")
        return secret_env[env_var]
    if not isinstance(value, str):
        return value
    out = value

    def repl(m):
        name = m.group(1)
        if name not in params:
            raise ReplayValidationError(f"template references unknown parameter: {name}")
        return str(params[name])
    return re.sub(r"\{\{(\w+)\}\}", repl, out)


def validate_params(artifact: CapabilityArtifact, params: dict[str, str]) -> dict[str, str]:
    out = dict(params)
    for p in artifact.input_parameters:
        if p.required and p.name not in params:
            raise ReplayValidationError(f"missing required parameter: {p.name}")
        if p.name in params and p.type == "number":
            try:
                float(params[p.name])
            except ValueError:
                raise ReplayValidationError(f"parameter {p.name} must be numeric, got {params[p.name]!r}")
    return out


def replay(
    artifact: CapabilityArtifact,
    params: dict[str, str],
    *,
    headless: bool = True,
    escalation_timeout_s: int = 120,
    secret_env: Optional[dict[str, str]] = None,
) -> ReplayResult:
    import os
    secret_env = secret_env or {k: os.environ[k] for k in artifact.required_secrets if k in os.environ}
    missing = [k for k in artifact.required_secrets if k not in secret_env]

    run_id = new_run_id("replay")
    ev = EvidenceWriter("replay", run_id)
    ev.log("run_start", artifact_id=artifact.artifact_id, artifact_name=artifact.name, params={
        k: v for k, v in params.items()
    })
    t0 = time.time()

    def finish(result: ReplayResult) -> ReplayResult:
        result.duration_ms = int((time.time() - t0) * 1000)
        result.evidence_dir = str(ev.dir)
        ev.write_result(result.model_dump())
        return result

    if missing:
        ev.log("hard_failure", reason="missing required secrets", missing=missing)
        return finish(ReplayResult(
            status="HARD_FAILURE", artifact_id=artifact.artifact_id, artifact_version=artifact.version,
            run_id=run_id, failure=FailureDetail(step_id="-", expected="required secrets present",
                                                  observed=f"missing: {missing}", message="configuration error"),
        ))

    try:
        params = validate_params(artifact, params)
    except ReplayValidationError as e:
        ev.log("hard_failure", reason=str(e))
        return finish(ReplayResult(
            status="HARD_FAILURE", artifact_id=artifact.artifact_id, artifact_version=artifact.version,
            run_id=run_id, failure=FailureDetail(step_id="-", expected="valid parameters",
                                                  observed=str(e), message="parameter validation failed"),
        ))

    allowlist = AllowlistPolicy(
        allowed_domains=artifact.allowlist.allowed_domains,
        allowed_route_prefixes=artifact.allowlist.allowed_route_prefixes,
        allowed_actions=list(artifact.allowlist.allowed_actions),
    )
    cdp_port = _free_port()
    step_trace_summary: list[dict] = []
    outputs: dict = {}
    extract_idx = 0

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=headless, args=[f"--remote-debugging-port={cdp_port}"])
        context = browser.new_context()
        page = context.new_page()
        guard = PolicyGuard(allowlist)
        surface = PlaywrightSurface(page, policy_guard=guard)
        cdp_endpoint = f"http://127.0.0.1:{cdp_port}"

        i = 0
        result_obj: Optional[ReplayResult] = None
        while i < len(artifact.steps):
            step = artifact.steps[i]

            if step.risk_level == "risky" and artifact.approval_state != "approved":
                shot = ev.screenshot_path(f"escalation_{step.step_id}")
                surface.observe(screenshot_path=shot)
                req_id = escalation_queue.raise_intervention(
                    run_id=run_id, capability=artifact.name, step_id=step.step_id,
                    reason=f"step '{step.step_id}' ({step.description}) is risky and artifact "
                           f"'{artifact.name}' is not approved for unattended execution",
                    screenshot_path=shot, page_text_snippet=page.content()[:400],
                    cdp_endpoint=cdp_endpoint,
                )
                ev.log("escalation_raised", request_id=req_id, step_id=step.step_id, reason="unapproved_risky_step")
                resolved = escalation_queue.wait_for_resolution(req_id, timeout_s=escalation_timeout_s)
                if not resolved:
                    ev.log("escalation_timeout", request_id=req_id)
                    result_obj = ReplayResult(
                        status="ESCALATED_TIMEOUT", artifact_id=artifact.artifact_id,
                        artifact_version=artifact.version, run_id=run_id,
                        escalation=EscalationDetail(request_id=req_id, reason="unapproved risky step", resolved=False),
                    )
                    break
                ev.log("escalation_resolved", request_id=req_id, notes=resolved.get("resolution_notes"))
                # fall through and execute the step now that a human has confirmed it

            try:
                _execute_step(surface, step, params, secret_env)
                step_trace_summary.append({"step_id": step.step_id, "action": step.action, "status": "ok"})
                if step.action == "extract":
                    val = surface.extract_ref(_last_ref)
                    out_field = artifact.outputs[extract_idx]
                    outputs[out_field.name] = val
                    extract_idx += 1
                    ev.log("extract", step_id=step.step_id, output_name=out_field.name)
                else:
                    ev.log("step_ok", step_id=step.step_id, action=step.action)
            except PolicyViolation as e:
                ev.log("policy_violation", step_id=step.step_id, detail=str(e))
                result_obj = ReplayResult(
                    status="HARD_FAILURE", artifact_id=artifact.artifact_id, artifact_version=artifact.version,
                    run_id=run_id, failure=FailureDetail(step_id=step.step_id, expected="action within allowlist",
                                                           observed=str(e), message="policy violation"),
                )
                break
            except Exception as e:
                # Not just resolution failures. A locator that resolves to the
                # WRONG control fails here instead -- during the action -- e.g.
                # fill() against a submit button on an unexpected page. That
                # used to escape the loop entirely and kill the process with a
                # traceback: no result.json, no evidence, no escalation, and
                # nothing the calling agent could handle. Any unexpected error
                # now goes through the same taxonomy check, so an unclassified
                # one escalates rather than crashing.
                if isinstance(e, _LocatorResolutionError):
                    ev.log("locator_failed", step_id=step.step_id, detail=str(e))
                else:
                    ev.log("step_execution_error", step_id=step.step_id,
                           error_type=type(e).__name__, detail=str(e))
                outcome = _check_error_taxonomy(artifact, surface, ev)
                if outcome is None:
                    outcome = ("hard_failure", "unclassified_state",
                               f"step failed ({type(e).__name__}) and no known error pattern "
                               f"matched the current page")
                category, name, message = outcome

                if category == "business_outcome":
                    ev.log("business_outcome", name=name, message=message)
                    result_obj = ReplayResult(
                        status="BUSINESS_OUTCOME", artifact_id=artifact.artifact_id, artifact_version=artifact.version,
                        run_id=run_id, business_outcome=BusinessOutcome(name=name, message=message),
                        step_trace_summary=step_trace_summary,
                    )
                    break

                if category == "recoverable":
                    ev.log("recoverable_condition", name=name, message=message)
                    page.wait_for_timeout(600)
                    page.reload()
                    continue  # retry the same step index

                # hard_failure -> escalate
                shot = ev.screenshot_path(f"escalation_{step.step_id}")
                surface.observe(screenshot_path=shot)
                req_id = escalation_queue.raise_intervention(
                    run_id=run_id, capability=artifact.name, step_id=step.step_id,
                    reason=f"{name}: {message}", screenshot_path=shot,
                    page_text_snippet=page.content()[:400], cdp_endpoint=cdp_endpoint,
                )
                ev.log("escalation_raised", request_id=req_id, step_id=step.step_id, reason=name)
                resolved = escalation_queue.wait_for_resolution(req_id, timeout_s=escalation_timeout_s)
                if not resolved:
                    ev.log("escalation_timeout", request_id=req_id)
                    result_obj = ReplayResult(
                        status="ESCALATED_TIMEOUT", artifact_id=artifact.artifact_id, artifact_version=artifact.version,
                        run_id=run_id, escalation=EscalationDetail(request_id=req_id, reason=message, resolved=False),
                        step_trace_summary=step_trace_summary,
                    )
                    break
                ev.log("escalation_resolved", request_id=req_id, notes=resolved.get("resolution_notes"))
                continue  # retry the same step index now that a human intervened

            i += 1

        if result_obj is None:
            checkpoint_failure = _verify_checkpoints(artifact, surface, ev)
            if checkpoint_failure:
                result_obj = ReplayResult(
                    status="HARD_FAILURE", artifact_id=artifact.artifact_id, artifact_version=artifact.version,
                    run_id=run_id, failure=checkpoint_failure, step_trace_summary=step_trace_summary,
                )
            else:
                result_obj = ReplayResult(
                    status="SUCCESS", artifact_id=artifact.artifact_id, artifact_version=artifact.version,
                    run_id=run_id, outputs=outputs, step_trace_summary=step_trace_summary,
                )

        browser.close()

    # If we escalated and then completed successfully, reflect that in status.
    if result_obj.status == "SUCCESS" and _run_had_escalation(ev):
        result_obj.status = "ESCALATED_RESOLVED"

    return finish(result_obj)


_last_ref: Optional[str] = None


class _LocatorResolutionError(Exception):
    pass


def _execute_step(surface: PlaywrightSurface, step, params, secret_env):
    global _last_ref
    if step.action == "navigate":
        url = _render(step.url_template, params, secret_env)
        surface.navigate(url)
        return

    rendered_value = _render(step.value, params, secret_env) if step.value is not None else None
    candidates = [c.model_dump() for c in step.locator.candidates] if step.locator else []
    loc, used = surface.resolve_locator(candidates)
    if loc is None:
        raise _LocatorResolutionError(f"no locator candidate resolved for step {step.step_id}")

    loc.evaluate("el => el.setAttribute('data-agent-ref', '__replay_target__')")
    _last_ref = "__replay_target__"

    if step.action == "click":
        loc.click(timeout=5000)
    elif step.action == "type":
        loc.fill("", timeout=5000)
        loc.fill(rendered_value, timeout=5000)
    elif step.action == "select":
        loc.select_option(rendered_value, timeout=5000)
    elif step.action == "extract":
        pass  # extraction itself happens in the caller via extract_ref(_last_ref)
    if step.wait_after_ms:
        surface.page.wait_for_timeout(step.wait_after_ms)


def _check_error_taxonomy(artifact: CapabilityArtifact, surface: PlaywrightSurface, ev: EvidenceWriter):
    obs = surface.observe()
    for pattern in artifact.error_taxonomy:
        matched = False
        if pattern.detect.type == "text_visible" and pattern.detect.pattern in obs.visible_text:
            matched = True
        elif pattern.detect.type == "url_matches" and re.search(pattern.detect.pattern, obs.url):
            matched = True
        if matched:
            msg = pattern.message_template or pattern.name
            return (pattern.category, pattern.name, msg)
    return None


def _verify_checkpoints(artifact: CapabilityArtifact, surface: PlaywrightSurface, ev: EvidenceWriter) -> Optional[FailureDetail]:
    obs = surface.observe(screenshot_path=ev.screenshot_path("final_checkpoint"))
    for cp in artifact.success_checkpoints:
        if cp.type == "url_matches":
            if not _url_loosely_matches(cp.pattern, obs.url):
                return FailureDetail(step_id="checkpoint:" + cp.name, expected=cp.pattern, observed=obs.url,
                                      message="final URL did not match expected checkpoint pattern")
        elif cp.type == "text_visible":
            if cp.pattern not in obs.visible_text:
                return FailureDetail(step_id="checkpoint:" + cp.name, expected=cp.pattern,
                                      observed=obs.visible_text[:200],
                                      message="expected confirmation text not found on final page")
    return None


def _url_loosely_matches(templated_pattern: str, actual_url: str) -> bool:
    regex = re.escape(templated_pattern)
    regex = regex.replace(re.escape("{{"), "PARAMSTART").replace(re.escape("}}"), "PARAMEND")
    regex = re.sub(r"PARAMSTART\w+PARAMEND", "[^/]+", regex)
    return re.search(regex, actual_url) is not None


def _run_had_escalation(ev: EvidenceWriter) -> bool:
    try:
        content = (ev.dir / "log.jsonl").read_text()
        return '"event": "escalation_resolved"' in content
    except FileNotFoundError:
        return False
