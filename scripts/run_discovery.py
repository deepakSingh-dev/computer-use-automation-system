#!/usr/bin/env python3
"""
Run the discovery agent for real against the live mock app, then record the
result as a capability artifact.

Usage:
    python3 -m scripts.run_discovery [--headless] [--out artifacts/open_subaccount.json]

Requires ANTHROPIC_API_KEY in the environment. Requires the mock app
(app/server.py) to already be running on 127.0.0.1:5055.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.discovery import run_discovery
from agent.recorder import build_artifact
from safety.policy import AllowlistPolicy
from scripts import capability_config as cfg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="artifacts/open_subaccount.json")
    ap.add_argument("--headless", action="store_true", default=True)
    ap.add_argument("--headed", dest="headless", action="store_false")
    ap.add_argument("--max-steps", type=int, default=20)
    args = ap.parse_args()

    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ERROR: ANTHROPIC_API_KEY is not set.", file=sys.stderr)
        sys.exit(1)

    allow = AllowlistPolicy(
        allowed_domains=cfg.allowlist().allowed_domains,
        allowed_route_prefixes=cfg.allowlist().allowed_route_prefixes,
        allowed_actions=list(cfg.allowlist().allowed_actions),
    )

    print(f"Starting discovery run against {cfg.START_URL} ...")
    result = run_discovery(
        goal=cfg.GOAL,
        start_url=cfg.START_URL,
        literal_params=cfg.PARAMS,
        secret_literals=list(cfg.SECRET_PARAMS.values()),
        allowlist=allow,
        max_steps=args.max_steps,
        headless=args.headless,
    )

    print(f"Discovery finished. success={result.success} summary={result.summary!r}")
    print(f"Evidence written to: {result.evidence_dir}")

    if not result.success:
        print("Discovery run did not succeed -- not building an artifact.", file=sys.stderr)
        sys.exit(2)

    artifact = build_artifact(
        discovery=result,
        capability_name="open_subaccount",
        description="Look up a member by ID and open a new sub-account for them, reaching "
                     "the confirmation screen and returning the confirmation number.",
        app_id="meridian-core",
        vendor_product="meridian-core",
        base_url=cfg.APP_BASE_URL,
        params=cfg.PARAMS,
        secret_params={cfg.SECRET_ENV_MAP[k]: v for k, v in cfg.SECRET_PARAMS.items()},
        allowlist=cfg.allowlist(),
        error_taxonomy=cfg.error_taxonomy(),
    )

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as f:
        json.dump(json.loads(artifact.model_dump_json()), f, indent=2)
    print(f"Artifact written to: {args.out}")
    print(f"  artifact_id={artifact.artifact_id} steps={len(artifact.steps)} "
          f"outputs={[o.name for o in artifact.outputs]} risk_level={artifact.risk_level}")


if __name__ == "__main__":
    main()
