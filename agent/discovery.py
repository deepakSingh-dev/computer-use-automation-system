"""
The discovery agent: an LLM-driven observe -> decide -> act loop against a
live Surface. This is the ONLY part of the system where the model is in the
decision loop -- everything downstream (artifact, replay) exists specifically
so this expensive, non-deterministic step only has to happen once per
capability.

Perception is accessibility-style (role/name/label/text), not screenshot
coordinates -- consistent with the surface.py design note about degrading
gracefully on non-semantic markup. A screenshot is still captured at each
step as an evidence artifact (for human debugging), but it is NOT what the
model reasons over.

The raw model transcript (every message, tool call, tool result) is written
to evidence as transcript.json. The `steps` trace this module also returns
is a *separate*, already-structured list consumed by agent/recorder.py to
build the artifact -- keeping "what the model said" decoupled from "the
reusable capability description" per the assignment's requirement.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional

import anthropic

from common.evidence import EvidenceWriter, new_run_id
from common.surface import PlaywrightSurface, PolicyViolation
from safety.policy import AllowlistPolicy, PolicyGuard, redact_deep

MODEL = "claude-sonnet-4-5"

TOOLS = [
    {
        "name": "click",
        "description": "Click an interactive element (button, link, checkbox) by its ref.",
        "input_schema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "The element ref from the current observation, e.g. 'ar3'."},
                "reason": {"type": "string", "description": "One sentence: why this click moves toward the goal."},
            },
            "required": ["ref", "reason"],
        },
    },
    {
        "name": "type_text",
        "description": "Type text into a text field (clears any existing value first).",
        "input_schema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "text": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["ref", "text", "reason"],
        },
    },
    {
        "name": "select_option",
        "description": "Choose an option in a <select> dropdown by its value.",
        "input_schema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "value": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["ref", "value", "reason"],
        },
    },
    {
        "name": "extract",
        "description": "Read the current text/value of an element and record it as a named output of this capability.",
        "input_schema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "output_name": {"type": "string", "description": "snake_case name for this output, e.g. 'confirmation_number'."},
                "reason": {"type": "string"},
            },
            "required": ["ref", "output_name", "reason"],
        },
    },
    {
        "name": "finish",
        "description": "Call this when the goal has been reached (success=true) or when you cannot proceed safely/at all (success=false).",
        "input_schema": {
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "summary": {"type": "string"},
                "checkpoint_text": {
                    "type": "string",
                    "description": "A short, exact snippet of text visible on the final page that proves success (only if success=true).",
                },
            },
            "required": ["success", "summary"],
        },
    },
]

SYSTEM_TEMPLATE = """You are operating a legacy back-office web application on behalf of a bank \
employee, through a set of tools. You do not have a mouse or keyboard directly -- you can only \
act via the provided tools (click, type_text, select_option, extract, finish).

GOAL: {goal}

You will be shown the page's interactive elements after every action (role, name, current value). \
Element refs (e.g. 'ar4') are only valid for the observation they came with -- always act on refs \
from the MOST RECENT observation.

Rules:
- Use the exact literal values given to you in the goal for any data you type or select. Do not \
  invent values.
- Take one action per turn.
- If a page shows an error, a validation message, or says a record was not found, that may be an \
  expected outcome, not necessarily a failure -- read it and decide whether to adjust or stop.
- If you reach a page that requires a permission you don't have (e.g. a supervisor-only action), \
  do not try to bypass it. Call finish(success=false, summary="...") and explain what's needed.
- Call `finish` as soon as the goal is met. Set checkpoint_text to a short, exact phrase visible on \
  the final page (e.g. a banner or heading) that proves the goal was reached.
- You are only permitted to act within: {allowlist_domains}. Do not attempt to navigate elsewhere.
"""


@dataclass
class TraceStep:
    index: int
    tool_name: str
    tool_input: dict
    locator_candidates: list[dict] = field(default_factory=list)
    url_before: str = ""
    url_after: str = ""
    extracted_value: Optional[str] = None


@dataclass
class DiscoveryResult:
    success: bool
    summary: str
    checkpoint_text: Optional[str]
    trace: list[TraceStep]
    run_id: str
    evidence_dir: str
    final_url: str


def _format_observation(obs, max_elements: int = 40) -> str:
    lines = [f"URL: {obs.url}", f"Title: {obs.title}", "", "Interactive elements:"]
    for e in obs.elements[:max_elements]:
        val = f" value={e.value!r}" if e.value else ""
        lines.append(f"  [{e.ref}] role={e.role} name={e.name!r}{val}")
    lines.append("")
    lines.append("Visible page text (truncated):")
    lines.append(obs.visible_text[:1200])
    return "\n".join(lines)


def run_discovery(
    *,
    goal: str,
    start_url: str,
    literal_params: dict[str, str],
    secret_literals: list[str],
    allowlist: AllowlistPolicy,
    max_steps: int = 20,
    headless: bool = True,
    api_key: Optional[str] = None,
) -> DiscoveryResult:
    from playwright.sync_api import sync_playwright

    client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
    run_id = new_run_id("discovery")
    ev = EvidenceWriter("discovery", run_id, secret_values=secret_literals)

    system_prompt = SYSTEM_TEMPLATE.format(goal=goal, allowlist_domains=allowlist.allowed_domains)
    ev.log("run_start", goal=goal, start_url=start_url, model=MODEL)

    trace: list[TraceStep] = []
    messages: list[dict] = []
    result = DiscoveryResult(False, "not started", None, [], run_id, str(ev.dir), start_url)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=headless, args=["--remote-debugging-port=9222"])
        context = browser.new_context()
        page = context.new_page()
        guard = PolicyGuard(allowlist)
        surface = PlaywrightSurface(page, policy_guard=guard)

        try:
            surface.navigate(start_url)
        except PolicyViolation as e:
            ev.log("policy_violation", detail=str(e))
            result.summary = f"blocked before start: {e}"
            ev.write_result({"success": False, "summary": result.summary})
            browser.close()
            return result

        # The initial navigation happens outside the model loop (we always
        # start discovery at a known entry point), but it's still a real step
        # of the flow and has to be replayable -- record it as trace step 0.
        trace.append(TraceStep(0, "navigate", {"url": start_url}, [], "", start_url))

        shot = ev.screenshot_path("initial")
        obs = surface.observe(screenshot_path=shot)
        ev.log("observe", url=obs.url, screenshot=shot, n_elements=len(obs.elements))
        messages.append({"role": "user", "content": f"{_format_observation(obs)}"})

        step_idx = 1
        finished = False
        start_time = time.time()

        while step_idx < max_steps and not finished:
            if time.time() - start_time > 180:
                ev.log("timeout")
                result.summary = "discovery run exceeded time budget"
                break

            resp = client.messages.create(
                model=MODEL, max_tokens=1024, system=system_prompt,
                tools=TOOLS, messages=messages,
            )
            assistant_content = [
                (b.model_dump() if hasattr(b, "model_dump") else b) for b in resp.content
            ]
            messages.append({"role": "assistant", "content": assistant_content})

            tool_use_blocks = [b for b in resp.content if b.type == "tool_use"]
            text_blocks = [b.text for b in resp.content if b.type == "text"]
            if text_blocks:
                ev.log("model_reasoning", text=" ".join(text_blocks)[:800],
                       secret_values=secret_literals)

            if not tool_use_blocks:
                messages.append({"role": "user", "content": "Please call one of the provided tools."})
                step_idx += 1
                continue

            tool_use = tool_use_blocks[0]
            name, tin, tool_id = tool_use.name, tool_use.input, tool_use.id
            ev.log("tool_call", tool=name, input=tin, secret_values=secret_literals)

            if name == "finish":
                finished = True
                result.success = bool(tin.get("success"))
                result.summary = tin.get("summary", "")
                result.checkpoint_text = tin.get("checkpoint_text")
                result.final_url = page.url
                ev.log("finish", success=result.success, summary=result.summary,
                       checkpoint_text=result.checkpoint_text)
                break

            try:
                tool_result_text, trace_step = _execute_tool(surface, ev, name, tin, step_idx)
            except PolicyViolation as e:
                ev.log("policy_violation", detail=str(e), tool=name, input=tin)
                result.summary = f"stopped: policy violation on {name}: {e}"
                result.success = False
                finished = True
                break
            except Exception as e:  # element not found, stale ref, etc. -- recoverable, tell the model
                ev.log("tool_error", tool=name, error=str(e))
                tool_result_text = f"Error executing {name}: {e}. Here is a fresh observation."
                trace_step = None

            if trace_step:
                trace.append(trace_step)

            shot = ev.screenshot_path(f"step{step_idx}_{name}")
            obs = surface.observe(screenshot_path=shot)
            ev.log("observe", url=obs.url, screenshot=shot, n_elements=len(obs.elements))

            messages.append({
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": tool_id, "content": tool_result_text},
                    {"type": "text", "text": _format_observation(obs)},
                ],
            })
            step_idx += 1

        if not finished:
            result.summary = result.summary or "max steps reached without calling finish"
            result.success = False

        result.trace = trace
        result.final_url = page.url
        # write_result() doesn't run through the same redaction path as log()
        # -- it's a distinct write, so it needs its own pass. summary and
        # final_url are free text/URLs the model produced and can carry a
        # member ID (e.g. ".../members/55021/...", "looked up member 55021").
        ev.write_result(redact_deep({
            "success": result.success, "summary": result.summary,
            "checkpoint_text": result.checkpoint_text, "final_url": result.final_url,
            "n_steps": len(trace),
        }))
        ev.write_json("transcript.json", redact_deep(scrub_messages(messages, secret_literals)))
        browser.close()

    return result


def _execute_tool(surface: PlaywrightSurface, ev: EvidenceWriter, name: str, tin: dict, step_idx: int):
    url_before = surface.page.url
    trace_step = None

    if name == "click":
        candidates = surface.derive_locator_candidates(tin["ref"])
        surface.click_ref(tin["ref"])
        trace_step = TraceStep(step_idx, "click", tin, candidates, url_before, surface.page.url)
        return "clicked.", trace_step

    if name == "type_text":
        candidates = surface.derive_locator_candidates(tin["ref"])
        surface.type_ref(tin["ref"], tin["text"])
        trace_step = TraceStep(step_idx, "type_text", tin, candidates, url_before, surface.page.url)
        return "typed.", trace_step

    if name == "select_option":
        candidates = surface.derive_locator_candidates(tin["ref"])
        surface.select_ref(tin["ref"], tin["value"])
        trace_step = TraceStep(step_idx, "select_option", tin, candidates, url_before, surface.page.url)
        return "selected.", trace_step

    if name == "extract":
        candidates = surface.derive_locator_candidates(tin["ref"])
        value = surface.extract_ref(tin["ref"])
        trace_step = TraceStep(step_idx, "extract", tin, candidates, url_before, surface.page.url, extracted_value=value)
        return f"extracted value: {value!r}", trace_step

    raise ValueError(f"unknown tool {name}")


def scrub_messages(messages: list[dict], secret_literals: list[str]) -> list[dict]:
    from common.evidence import scrub
    return scrub(messages, secret_literals)
