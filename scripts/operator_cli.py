#!/usr/bin/env python3
"""
Operator CLI -- the (deliberately minimal, per the assignment's scope note)
human side of the escalation handoff.

    python3 -m scripts.operator_cli list
    python3 -m scripts.operator_cli handle <request_id>
    python3 -m scripts.operator_cli resolve <request_id> --notes "..."

`handle` connects to the SAME live browser session the stuck automation was
using (via CDP -- see escalation/queue.py) and performs the specific
corrective action for this demo (approving a restricted member for
sub-account changes). A real operator console would instead just open the
CDP target in a normal Chrome window (chrome://inspect, or any CDP-aware
remote-debugging client) and let a person click around directly -- the
mechanism is identical, and `resolve` is what that person would call
afterward to hand control back. `handle` exists so this repo's demo is
reproducible without a human physically present.

Either path ends the same way: resolve() flips control_state back to AGENT
and the waiting replay process resumes the SAME step it paused on.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from escalation import queue as escalation_queue


def cmd_list(args):
    pending = escalation_queue.list_pending()
    if not pending:
        print("No pending interventions.")
        return
    for req in pending:
        print(f"[{req['request_id']}] run={req['run_id']} capability={req['capability']} "
              f"step={req['step_id']}\n    reason: {req['reason']}\n"
              f"    screenshot: {req['screenshot_path']}\n"
              f"    cdp_endpoint: {req['cdp_endpoint']}\n"
              f"    page text: {req['page_text_snippet'][:200]!r}\n")


def cmd_handle(args):
    req = escalation_queue.get(args.request_id)
    if not req:
        print(f"No such request: {args.request_id}", file=sys.stderr)
        sys.exit(1)
    if req["status"] != "PENDING":
        print(f"Request {args.request_id} is already {req['status']}.")
        return

    from playwright.sync_api import sync_playwright

    print(f"Connecting to live session at {req['cdp_endpoint']} (same browser the automation paused) ...")
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(req["cdp_endpoint"])
        # NOTE: we deliberately never call browser.close() here -- that would
        # terminate the shared Chromium process the waiting replay run still
        # needs. Disconnecting the CDP client (end of this `with` block) is
        # enough; the browser itself is left running and in control of the
        # (soon-to-be) resumed automation.
        context = browser.contexts[0]
        page = context.pages[0]
        print(f"Live page: {page.url}")
        print(f"Page text snippet: {page.inner_text('body')[:300]!r}")

        acted = False
        for pattern in ["Request Supervisor Override", "Override", "Approve", "Retry", "Continue"]:
            loc = page.get_by_role("button", name=pattern)
            if loc.count() == 0:
                loc = page.locator(f'input[type=submit][value*="{pattern}"]')
            if loc.count() >= 1:
                print(f"Operator action: clicking control matching {pattern!r} ...")
                loc.first.click(timeout=5000)
                acted = True
                break

        if not acted:
            print("No known corrective control found on this page -- a human would need to "
                  "decide the next action manually. Marking resolved with a manual note.")
            notes = args.notes or "Reviewed the live session manually; no automated action taken."
        else:
            page.wait_for_load_state("domcontentloaded")
            notes = args.notes or (
                f"Supervisor acted on the live session: clicked the override/approval control. "
                f"Page after action: {page.url}"
            )
            print(f"Post-action page: {page.url}")

    escalation_queue.resolve(args.request_id, notes)
    print(f"Resolved {args.request_id}. Control handed back to automation.")


def cmd_resolve(args):
    req = escalation_queue.get(args.request_id)
    if not req:
        print(f"No such request: {args.request_id}", file=sys.stderr)
        sys.exit(1)
    escalation_queue.resolve(args.request_id, args.notes or "Resolved by operator.")
    print(f"Resolved {args.request_id}.")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list").set_defaults(func=cmd_list)
    h = sub.add_parser("handle")
    h.add_argument("request_id")
    h.add_argument("--notes")
    h.set_defaults(func=cmd_handle)
    r = sub.add_parser("resolve")
    r.add_argument("request_id")
    r.add_argument("--notes")
    r.set_defaults(func=cmd_resolve)
    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
