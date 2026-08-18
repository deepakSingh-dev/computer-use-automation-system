# REPORT: Computer-Use Automation System

## 1. Architecture

Single-process, synchronous, file-backed. Four things talk to each other
through narrow interfaces and nothing else:

```
discovery agent (LLM loop)  --\
                                >  Surface  <->  live browser (Playwright)
replay engine (deterministic) -/
        |                              |
        v                              v
   CapabilityArtifact (JSON)     EvidenceWriter (JSONL + PNG)
```

- **Surface** (`common/surface.py`) is the one seam both the discovery agent
  and the replay engine depend on. Neither talks to Playwright directly.
  Perception is accessibility-style (role/name/label/text scraped from the
  live DOM via injected JS), not screenshot coordinates and not raw CSS --
  chosen specifically because the brief calls out "no clean DOM" as the
  common case, and role/name survives markup churn far better than CSS
  selectors or pixel coordinates do. This is also the extension point for
  desktop support later (section 4).
- **The LLM is in the loop exactly once per capability** -- during
  discovery. Everything downstream exists so that expensive, non-deterministic
  step doesn't have to happen again. This is the through-line the assignment
  states explicitly, and it drove most of the other decisions below.
- **Recording is a deterministic post-process, not something the model
  self-reports** (`agent/recorder.py`). The model only ever says *which*
  element to act on (an ephemeral ref); the system independently derives
  the durable locator from that element's real attributes at the moment of
  the action. Parameterization (which literal values become `{{params}}`)
  is exact-string substitution driven by an explicit map the discovery
  operator supplies, not something the model is asked to infer. I chose
  this over "ask the model to describe the artifact" because the artifact
  is the thing production trusts -- it shouldn't inherit the model's
  unreliability on a task (self-report accuracy) it wasn't run to do.
- **Replay is a plain state machine over the artifact's steps**
  (`replay/engine.py`) with one integration point back out to a human
  (`escalation/queue.py`). No LLM dependency, no network dependency beyond
  the target app itself.
- **Single process, file-backed evidence and queue, no message broker.**
  For the scale of this exercise (one run at a time, one intervention in
  flight) a queue/DB adds nothing but ceremony. The escalation queue's
  interface (raise / poll / resolve) is the same shape a real queue would
  expose, so swapping the backing store later doesn't touch the replay
  engine or the operator CLI. This is a deliberate "design for it, don't
  build it" choice consistent with the assignment's framing.

**Trade-off called out explicitly**: perception re-scans the live DOM on
every observation rather than diffing against a cached tree. Simpler and
correct, at the cost of one JS round-trip per step. At the request rates
this system operates at (human-speed UI flows, not high-frequency polling)
that cost is irrelevant; it would need revisiting for a very different
workload.

## 2. Artifact schema

`artifact/schema.py`. The central design bet: **every locator is a
*ranked list* of candidate strategies, not one selector.**

```
LocatorSpec.candidates = [
  {strategy: role_name, role, name, confidence: 0.9},
  {strategy: css_id,    id,          confidence: 0.8},
  {strategy: label,     label,       confidence: 0.85},
  {strategy: text,      text,        confidence: 0.7},
  {strategy: css_nth,   tag, nth,    confidence: 0.3},
]
```

Replay tries them in order and records which tier actually resolved. This
does three things at once: it's what makes replay tolerant of small,
legitimate markup drift (a class name changes, a `role_name` match still
works); it gives a monitoring signal for free (an artifact that suddenly
needs its `css_nth` fallback in production is telling you something
changed); and it's how tenant-variant reuse (section 4) works without a
special mechanism -- the fallback chain *is* the tolerance for per-tenant
branding differences.

Other decisions, and why:

- **`risk_level` and `approval_state` are separate fields.** Risk is a
  property of a step (is this action reversible?); approval is a property
  of the artifact's lifecycle (has a human signed off on unattended use?).
  Conflating them would make it impossible to represent "this capability
  has one risky step, and it's approved" vs. "risky and still in review" --
  exactly the distinction the safety model needs (section 6).
- **Secrets are a type, not a convention** (`SecretRef{env_var}`). A step's
  `value` field is `Union[str, SecretRef]` at the schema level, so "this is
  a secret" is enforced by the type checker, not by hoping nobody stores a
  literal password. Discovery time still needs the real credential to
  actually log in; the recorder is what converts it to a `SecretRef` before
  anything touches disk (see `safety/policy.redact` + the transcript
  scrubber in `common/evidence.py`).
- **`error_taxonomy` lives on the artifact, and is hand-authored, not
  derived from the trace.** A single happy-path discovery run never
  observes "member not found" or "restricted." A human reviewer (or a
  future dedicated error-exploration discovery mode -- see Cuts) adds these
  the same way they'd annotate any other recording. This is the honest
  answer given the scope: I did not want to fabricate error-state discovery
  that the current agent loop doesn't actually do.
- **`extends` / `overrides`** exist on the schema (unused by the one
  artifact this repo produces) specifically so tenant specialization
  (section 4) has somewhere to go without a schema migration later.
- **Outputs are typed and locator-backed**, not just "whatever the model
  printed." An output's locator goes through the same ranked-candidate
  resolution as any other step. One bug I hit and fixed during development:
  a naive extraction locator can end up keyed on the *volatile value it's
  extracting* (e.g., a `role_name` candidate whose "name" is literally the
  confirmation number just generated) -- which is guaranteed to break the
  very next run, since replay produces a *different* confirmation number.
  The fix was two-fold: perception now also surfaces elements that merely
  carry a stable `id` attribute (not just interactive controls) as a
  `css_id` locator tier, and `role_name` is only trusted for genuine
  semantic roles (button/link/textbox/...), never the generic fallback role
  assigned to arbitrary DOM nodes. This is exactly the kind of thing the
  ranked-candidate design is meant to catch -- it showed up in testing
  precisely because the mechanism forces you to be honest about which
  signals are actually durable.

## 3. Determinism & error handling

Determinism comes from three things together, not one: (1) the ranked
locator resolution above, so *finding* the target element doesn't depend on
brittle assumptions; (2) explicit `success_checkpoints` verified after every
step sequence completes, so "the click didn't error" is never conflated with
"the flow actually got where it should have" (a checkpoint failure is a hard
failure even if no individual step threw); (3) all runtime branching resolved
against the artifact's `error_taxonomy`, never against ad hoc exception
handling.

The three-way split the assignment asks for is implemented as literal
categories on `ErrorPattern`:

- **`business_outcome`** -- "no such member," "deposit below minimum." The
  replay engine stops and returns `BUSINESS_OUTCOME` with a name and
  message. This is a distinct status from both `SUCCESS` and `HARD_FAILURE`
  in the result contract (`replay/result.py`) specifically so a calling
  agent can't accidentally treat "no such member" as either "it worked" or
  "something is broken" -- it has to handle it as its own case, which
  matches what it actually is.
- **`recoverable`** -- transient conditions the system should absorb
  transparently rather than surface at all. Two layers: generous, retried
  waits inside locator resolution itself (Playwright's own auto-waiting,
  plus the multi-tier candidate loop) absorb ordinary load latency without
  needing a labeled error pattern at all -- demonstrated by the mock app's
  `?simulate=slow` route, which adds real server-side latency to a page the
  flow depends on. For a labeled recoverable pattern (a known dismissible
  interstitial, say), the engine's generic path is wait + reload + retry
  the same step, bounded by `retry_max_attempts`. I kept this path generic
  rather than building a bespoke recovery action per pattern, since the
  mock app didn't warrant one and a generic wait/retry is the honest
  minimum viable version of "recoverable."
- **`hard_failure`** -- a known named failure mode (the RESTRICTED-member
  permission wall) *or* the default when a step fails and nothing in the
  taxonomy explains why. That default matters: an unclassified failure is
  never silently swallowed or retried forever -- it always escalates
  (section 5). This is the conservative choice: better to interrupt a
  human than to guess. The engine's per-step handler catches any exception
  a step raises, not just locator-resolution failures -- a locator that
  resolves to the *wrong* control (rather than failing to resolve at all)
  fails during the action itself, and that path needs the same taxonomy
  check and the same escalation guarantee, or it's a silent gap in the
  "always escalates" claim. This surfaced for real during validation: an
  early version only caught resolution errors, and a wrong-control match
  against the RESTRICTED-member page crashed the process outright instead
  of escalating -- see section 7.

All three are exercised against the live app in `/evidence` (see REPORT
section 5 and the README demo path) -- not simulated in isolation.

## 4. Heterogeneity & multi-tenant

**Surface abstraction.** Nothing above `common/surface.py` knows Playwright
exists. A `DesktopSurface` would implement the same four methods
(`observe`, `click_ref`/`type_ref`/`select_ref`, `derive_locator_candidates`,
`resolve_locator`) against OS accessibility APIs (UIAutomation on Windows,
the AX API on macOS) instead of a DOM. The `LocatorCandidate` strategies
would gain parallel tiers -- `automation_id` roughly where `css_id` sits,
`control_type_name` roughly where `role_name` sits -- but the *envelope*
(an ordered, confidence-ranked list, tried in order, with the winning tier
logged) is unchanged, because that envelope was never about the DOM in the
first place; it was about "some signals are more durable than others,"
which is equally true of a Win32 control tree. The artifact schema and
replay engine would not need to change at all; only a new `Surface`
implementation and a small addition to the `LocatorCandidate` strategy enum.

**Multi-tenant reuse.** The schema already carries `TargetSpec.vendor_product`
/ `tenant_id` and an artifact-level `extends` / `overrides` pair for exactly
this. The intended shape: record once against a reference ("base") tenant --
`tenant_id: null` -- and for a second tenant running the same vendor product
with, say, different branding or a relabeled button, create a thin artifact
that sets `extends: base_artifact_id@version` and an `overrides` map for only
what actually differs (a `base_url`, one `LocatorCandidate.name`, maybe an
extra confirmation step a stricter tenant requires). The ranked-candidate
design does a lot of this work automatically before an override is even
needed -- `role_name` targeting a button by its accessible name survives a
CSS/branding change untouched; only a genuine copy or structure change needs
an explicit override. I did not build the `extends` resolution logic itself
(loading a base artifact and merging overrides) -- it's a well-scoped,
mechanical addition, but building it against a single tenant would have been
demonstrating infrastructure rather than judgment, which the assignment
explicitly says isn't the point.

**Drift detection.** Every replay already logs which candidate tier
resolved each step (`step_ok` / `locator_failed` events in
`evidence/replay/*/log.jsonl`). A tenant whose replays start consistently
resolving through `css_nth` instead of `role_name`, or start hitting
`locator_failed` -> unclassified `hard_failure`, is showing exactly the
signal a drift monitor needs -- aggregate that per artifact-per-tenant over
time and you get a confidence/staleness score without adding anything to
the runtime path. This ties to the stretch goal "confidence & approval,"
which I scoped out of the build for the same reason as `extends`
resolution: real signal, not much judgment left to demonstrate in wiring it
up.

## 5. Escalation & handoff

The core commitment: automation and a human share the *same* live browser
session, never a fresh one, via Chrome DevTools Protocol.

1. Replay launches Chromium with a CDP port open, always (not just when
   needed -- opening it costs nothing and means escalation never has to
   restart the browser).
2. On a hard failure, or a risky step in a `draft`-approval artifact, the
   engine writes an `InterventionRequest` (capability, step, reason,
   screenshot, page snippet, the CDP endpoint) to a small file-based queue
   (`escalation/queue.py`) and blocks, polling for resolution.
3. A human -- or, in this repo's reproducible demo path,
   `scripts/operator_cli.py handle`, which does *the same kind of thing* a
   person would -- connects to that exact session with
   `chromium.connect_over_cdp(...)`, grabs the one open page (same DOM,
   same cookies, same auth), acts on it, then resolves the request with a
   note describing what happened.
4. The waiting replay process detects the resolution and retries the exact
   step that triggered escalation -- not a full restart -- since the human's
   action (granting a supervisor override) changed the *page state* the
   next locator resolution needs, not the artifact's step sequence.

This is demonstrated for real in this repo, not just described: a replay
against a RESTRICTED member hits the permission wall, raises an
intervention, and a second process (`operator_cli.py handle`) connects to
the live paused browser, clicks the actual "Request Supervisor Override"
control, and hands back control -- after which the original process resumes
and finishes with `status: ESCALATED_RESOLVED` and a real extracted
confirmation number. See `evidence/replay/` for the full log of that run.

**Why CDP instead of literally driving Playwright's own object handles
across processes**: Playwright's in-process `Page` object can't be handed
between processes, but the underlying browser it's driving is just a
regular Chromium instance with a debugging port -- CDP is the standard way
to attach a *second, independent* client to that same instance. That
second client can be `operator_cli.py`, but it could equally be a person
opening `chrome://inspect` or any CDP-aware remote tool and clicking around
by hand; `resolve()` is the same call either way. I built the scripted path
so the demo is reproducible without a person physically at a keyboard, and
documented the manual path in the README as the literal human-in-the-loop
case the mechanism was built for.

**What's genuinely mocked, per the assignment's own scope note**: there's
no operator web console with a live video feed -- `operator_cli.py list`
and a screenshot file are the "console." The mechanism underneath it
(pause / same-session takeover / resume, with control state tracked in the
queue) is real and is what the assignment asked to be real.

## 6. Safety

**Allowlist enforcement is one code path, not a convention every caller has
to remember.** Every action from both the discovery agent and the replay
engine passes through `PolicyGuard.check()` inside `Surface` itself
(`safety/policy.py`) -- an out-of-allowlist navigation raises
`PolicyViolation` before it happens, not after. Discovery treats a
violation as an immediate stop (the run ends, unsuccessfully, evidence
records why); replay treats it as an immediate `HARD_FAILURE`. Neither the
model's judgment nor a bug in a specific step can route around this,
because it isn't in either of their code paths -- it's underneath both.

**Risky vs. safe is a heuristic default a reviewer can override, applied
conservatively.** `classify_risk()` flags anything whose accessible name
matches action verbs like confirm/submit/approve/delete/transfer/override
as risky; everything else (navigation, reads, extraction) is safe by
default. In this repo's one capability, that correctly flags "Confirm and
Open Account" -- the account-creation submission -- and nothing else. An
artifact containing a risky step cannot run unattended until
`approval_state == "approved"`; while in `draft`, replay treats reaching
that step exactly like an escalation (pauses, raises an intervention,
requires a human to confirm before proceeding) rather than either blocking
outright or executing it silently. That's the conservative-handling
decision the assignment asks for, made explicit rather than implicit.

**Secrets never exist as literals outside the live session.** `SecretRef`
means a credential is never written into an artifact in the first place;
`EvidenceWriter` additionally scrubs any literal secret value from every
log line and the full discovery transcript (belt-and-suspenders: field-name
based redaction *and* exact-value substring scrubbing, since a secret can
show up under an unpredictable key in a raw model transcript). Secrets are
supplied to `EvidenceWriter` once, at construction, rather than per log
call -- the first version took them per-call, and the discovery run's
`run_start` event logs the goal text (which embeds the operator's password)
through a call site that simply forgot to pass them. Requiring it once per
run instead of once per call closes that class of gap the same way
`PolicyGuard` closes it for the allowlist: by making it structural rather
than something every caller has to remember. Regulated data more broadly
(account/member numbers) is masked in logs via a digit-run redaction pass
that recurses through nested dicts and lists, not just top-level fields --
an earlier version only redacted top-level string values, so a replay's
`params` dict (which is exactly where a member ID lives) went to disk
unmasked. The escalation queue's intervention records go through the same
redaction before they're written, since `page_text_snippet` is scraped
live off an account-servicing page and is the field most likely to carry
regulated data by accident. All of this is deliberately loose masking, not
the mechanism -- logs exist to debug the mechanism, not to reproduce
customer records.

**Limits of this model, stated plainly**: `classify_risk` is a name-pattern
heuristic; it will misclassify a risky action whose control happens to be
labeled blandly ("OK," "Yes"), and a reviewer has to actually look at every
artifact before approving it -- the system does not (and, with this design,
cannot) verify that a human reviewer did a good job, only that one had to
sign off at all. There's also no RBAC on the operator CLI -- anyone who can
run it can resolve any pending escalation. Both are reasonable to defer for
a take-home; neither would be reasonable to defer in production.

## 7. Cuts

What's deliberately thin, and why:

- **No queue/DB, no services boundary.** File-backed evidence and a
  file-backed escalation queue, single synchronous process. Correct for
  one run at a time; the interfaces (`EvidenceWriter`, `escalation/queue.py`)
  are already shaped so swapping the backing store doesn't touch the
  replay engine, but I didn't build the swap. The assignment explicitly
  says not to prematurely build scaling infrastructure -- this is that
  principle applied literally.
- **`extends`/`overrides` resolution for multi-tenant reuse is schema-only,
  not implemented.** Discussed in section 4. Building it against a single
  tenant would demonstrate plumbing, not judgment.
- **No `DesktopSurface`.** Discussed in section 4; the seam is there, the
  second implementation isn't, per the assignment's explicit scope note.
- **Error taxonomy is hand-authored per capability, not learned or
  discovered automatically.** A dedicated "explore known error states"
  discovery mode (deliberately drive the agent at bad inputs, restricted
  records, etc., and harvest taxonomy entries from what it finds) is the
  natural next step and would remove the manual-authoring step entirely.
- **No confidence/staleness scoring, despite the drift-detection signal
  already being logged.** The data needed (which locator tier resolved,
  per run) is there; aggregating it into a score and gating on it is the
  next build, not this one.
- **No assisted fallback** (bounded, policy-checked LLM recovery for a
  single failed replay step). Deliberately excluded -- it's listed as a
  stretch goal, and mixing "deterministic replay" with "sometimes calls an
  LLM mid-step" is exactly the kind of scope creep that would have diluted
  the one thing the assignment says matters most: a real, coherent,
  end-to-end vertical slice.
- **The locator fallback chain is not confidence-gated at the point of
  action.** A real replay of the LLM-discovered artifact hit this
  directly: on the RESTRICTED-member page, a step's ranked candidates fell
  through to a low-confidence `css_nth` match that resolved to the
  "Request Supervisor Override" button instead of the intended field --
  the *wrong* control, not a resolution failure. That specific case is
  harmless (it failed loudly, on a `type`/`fill` action against a
  non-fillable element) and is exactly what section 3's exception-handling
  fix is for, but the underlying gap is real: nothing currently stops a
  low-confidence candidate from being *acted on* just because it resolved
  to something. The honest fix is a confidence floor on the resolved
  candidate before acting -- refuse and escalate rather than click/fill
  through a `css_nth`-tier match -- and I did not build it. Given more
  time this is the first thing I'd add, ahead of the `extends` resolver:
  it's a correctness gap in the mechanism the whole safety story leans on,
  not a missing feature.
- **Single capability, one target app.** I built one flow (multi-step:
  search -> detail -> form -> confirm) deeply rather than several
  shallowly, per the assignment's explicit "depth over breadth" guidance,
  and validated the replay engine against three distinct outcomes (success,
  business outcome, and a full escalation/handoff cycle) against that one
  flow rather than building more flows.

**What I'd build next, in order:** (1) a confidence floor on locator
resolution, gating action on match quality rather than only on whether
something resolved -- found via a real replay of the LLM-discovered
artifact, and the highest-priority fix because it's a gap in the mechanism
everything else depends on; (2) the `extends`/override resolver, since it's
the highest-leverage piece of unfinished multi-tenant work and mostly
mechanical; (3) a confidence/drift score computed from existing evidence
logs, since the raw signal already exists; (4) a second, error-focused
discovery mode to remove hand-authored error taxonomies.
