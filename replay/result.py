"""
The replay result contract. This is what a calling AI agent actually sees --
per the assignment's requirement, it must distinguish cleanly between three
very different things:

  SUCCESS            the capability completed; `outputs` is populated.
  BUSINESS_OUTCOME    the capability ran correctly and reached a known,
                      named non-happy-path result (e.g. "member not found").
                      This is NOT an error from the caller's point of view --
                      it's an answer. `business_outcome` is populated.
  ESCALATED_RESOLVED  the run hit something it couldn't handle alone, a human
                      took over the live session, and the run then completed.
  ESCALATED_TIMEOUT   escalation was raised but no human resolved it in time.
  HARD_FAILURE        something broke that isn't a known business outcome and
                      wasn't resolved by escalation. `failure` carries enough
                      detail (step, expected, observed) to debug it.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel

ReplayStatus = Literal[
    "SUCCESS", "BUSINESS_OUTCOME", "ESCALATED_RESOLVED", "ESCALATED_TIMEOUT", "HARD_FAILURE"
]


class BusinessOutcome(BaseModel):
    name: str
    message: str


class FailureDetail(BaseModel):
    step_id: str
    expected: str
    observed: str
    message: str


class EscalationDetail(BaseModel):
    request_id: str
    reason: str
    resolved: bool
    human_notes: Optional[str] = None


class ReplayResult(BaseModel):
    status: ReplayStatus
    artifact_id: str
    artifact_version: str
    run_id: str
    outputs: dict = {}
    business_outcome: Optional[BusinessOutcome] = None
    failure: Optional[FailureDetail] = None
    escalation: Optional[EscalationDetail] = None
    step_trace_summary: list[dict] = []
    evidence_dir: str = ""
    duration_ms: int = 0
