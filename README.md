# Computer-Use Automation System (interface.ai take-home)

A small, real, end-to-end implementation of: **an LLM discovers a flow once
(computer use) &rarr; it's recorded as a typed, reviewable capability artifact
&rarr; the artifact replays deterministically in production, without the LLM
&rarr; a human can take over the live session when the system gets stuck.**

Target surface: a self-contained mock "core banking" back-office app
(`app/server.py`) built specifically to be legacy-flavored -- table layouts,
no `data-testid`s, ambiguous repeated control text -- so the locator strategy
actually has to earn its robustness rather than relying on clean markup.

See `/REPORT.md` for the design write-up (architecture, artifact schema,
determinism & error handling, heterogeneity/multi-tenant story, escalation
model, safety model, and cuts).

## 1. Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 -m playwright install chromium
```

You'll need an Anthropic API key **only** for the discovery step (replay
never calls an LLM):

```bash
export ANTHROPIC_API_KEY=sk-ant-...
```

## 2. Run the target app

```bash
python3 -m app.server
# serves http://127.0.0.1:5055
```

Demo operator credentials: `operator1` / `demo-pass` (not real; local demo
app only). Leave this running in its own terminal for everything below.

## 3. Demo path

### a. Discovery -- a real LLM-driven run that produces a capability artifact

```bash
python3 -m scripts.run_discovery --out artifacts/open_subaccount.json
```

This drives the live app with Claude in the loop (goal: look up a member,
open a new sub-account, reach the confirmation screen, extract the
confirmation number), then records the trace as
`artifacts/open_subaccount.json`. Raw evidence (structured log, screenshots,
full model transcript) lands in `evidence/discovery/<run_id>/`.

### b. Deterministic replay -- the production execution path, no LLM

Happy path (parameters match a real member; `--approve` marks the artifact
approved so its one risky step, "Confirm and Open Account", doesn't pause
for human sign-off):

```bash
python3 -m scripts.run_replay --artifact artifacts/open_subaccount.json \
  --param member_id=55021 --param account_type=Savings --param deposit_amount=150.00 \
  --approve
```

A business outcome, not a crash (unknown member ID):

```bash
python3 -m scripts.run_replay --artifact artifacts/open_subaccount.json \
  --param member_id=00000 --param account_type=Savings --param deposit_amount=150.00 \
  --approve
```

### c. Escalation -- a hard failure that needs a human, live-session handoff

Member `99999` is flagged RESTRICTED in the mock app and requires a
supervisor override the automation can't grant itself. Run this in one
terminal:

```bash
python3 -m scripts.run_replay --artifact artifacts/open_subaccount.json \
  --param member_id=99999 --param account_type=Savings --param deposit_amount=150.00 \
  --approve --escalation-timeout 90
```

It will pause and print nothing further while it waits. In a second
terminal, see the pending intervention and its context:

```bash
python3 -m scripts.operator_cli list
```

Take control of the **same live browser session** and act on it, then hand
control back:

```bash
python3 -m scripts.operator_cli handle <request_id>
```

The paused `run_replay` process resumes automatically and finishes with
`status: ESCALATED_RESOLVED`. (A real operator could instead open the
`cdp_endpoint` shown by `list` directly in a CDP-aware browser and click
around by hand, then run `operator_cli.py resolve <request_id> --notes "..."`
themselves -- `handle` just automates that same interaction for a
reproducible demo.)

### d. Running without live services

`tests/` covers the parts that don't need a browser or an API key (schema
validation, policy/allowlist enforcement, recorder parameterization logic,
replay templating and checkpoint matching) and runs standalone:

```bash
pytest tests/ -v
```

## 4. Repository layout

```
app/            mock legacy banking demo app (the proxy target)
common/         Surface abstraction (perception+action) and evidence logging
artifact/       CapabilityArtifact schema (pydantic)
agent/          discovery.py (LLM loop) + recorder.py (trace -> artifact)
replay/         deterministic replay engine + result contract
safety/         allowlist enforcement, risk classification, redaction
escalation/     intervention queue + control-transfer state
scripts/        CLI entry points (run_discovery, run_replay, operator_cli)
artifacts/      saved capability artifacts (JSON)
evidence/       structured logs + screenshots per run (discovery/replay)
tests/          unit tests for the load-bearing, browser-free logic
```

## 4a. `evidence/_dev_validation/`

Before spending real API budget on the actual discovery run, I validated
the replay engine, escalation/CDP handoff, and the recorder's artifact-
assembly logic against the real running app using scripted (non-LLM) action
sequences that exercise the exact same code paths a real discovery run
does. That's what's in this folder -- it's not the required deliverable
evidence (see `evidence/discovery/` and `evidence/replay/` for that), it's
here for transparency about how the system was de-risked, and because it's
what caught a couple of real bugs (see REPORT.md section 2 and section 6)
before they could show up in the real run.

## 5. What's mocked, and why

- **The target application** is a local mock, not a real bank system --
  required by the assignment ("we are not giving you access to a real bank
  system"). It's deliberately legacy-styled (see REPORT.md).
- **The operator console** is a CLI (`operator_cli.py`), not a web UI --
  explicitly in-scope per the assignment's scope note ("mock the operator
  UI if needed... make the handoff mechanism and control-transfer model
  real"). The handoff itself (pause, same-session CDP takeover, resume) is
  real and is exercised end-to-end in the demo above.
- **Multi-tenant and desktop-surface support** are design-only, per the
  assignment ("we don't expect you to implement multi-tenant or desktop
  support") -- covered in REPORT.md section 4.
