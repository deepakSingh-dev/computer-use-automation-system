#!/usr/bin/env python3
"""
Deterministic replay of a saved capability artifact -- the path an AI agent
would trigger in production. No LLM involved.

Usage:
    python3 -m scripts.run_replay --artifact artifacts/open_subaccount.json \
        --param member_id=55021 --param account_type=Savings --param deposit_amount=150.00 \
        [--approve] [--headed] [--escalation-timeout 90]
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from artifact.schema import CapabilityArtifact
from replay.engine import replay
from scripts import capability_config as cfg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--artifact", required=True)
    ap.add_argument("--param", action="append", default=[], help="name=value, repeatable")
    ap.add_argument("--approve", action="store_true", help="mark the artifact approved before running (skips the risky-step confirmation gate)")
    ap.add_argument("--headed", dest="headless", action="store_false", default=True)
    ap.add_argument("--escalation-timeout", type=int, default=120)
    args = ap.parse_args()

    with open(args.artifact) as f:
        artifact = CapabilityArtifact.model_validate(json.load(f))

    if args.approve:
        artifact.approval_state = "approved"

    params = {}
    for kv in args.param:
        k, _, v = kv.partition("=")
        params[k] = v

    os.environ.setdefault(cfg.SECRET_ENV_MAP["operator_username"], cfg.OPERATOR_USERNAME)
    os.environ.setdefault(cfg.SECRET_ENV_MAP["operator_password"], cfg.OPERATOR_PASSWORD)

    print(f"Replaying artifact {artifact.artifact_id} ({artifact.name} v{artifact.version}) "
          f"approval_state={artifact.approval_state} with params={params}")
    result = replay(artifact, params, headless=args.headless, escalation_timeout_s=args.escalation_timeout)

    print("\n=== REPLAY RESULT ===")
    print(json.dumps(json.loads(result.model_dump_json()), indent=2))
    sys.exit(0 if result.status in ("SUCCESS", "BUSINESS_OUTCOME", "ESCALATED_RESOLVED") else 1)


if __name__ == "__main__":
    main()
