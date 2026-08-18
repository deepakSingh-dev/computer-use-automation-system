"""
The Capability Artifact is the contract between:
  - the discovery run that produced it (an LLM figuring the flow out once),
  - a human reviewer (who has to be able to read it and judge if it's safe
    to approve for unattended use), and
  - an AI agent in production (who calls it by name with typed args and gets
    typed outputs back -- and never sees a browser).

Design decisions (see REPORT.md "Artifact schema" for the full reasoning):
  - Steps carry an ORDERED LIST of locator candidates (most to least robust),
    not a single selector. Replay tries them in order and records which tier
    actually resolved -- that record is what a drift-detection signal would
    be built from later (see REPORT.md "Heterogeneity & multi-tenant").
  - error_taxonomy entries are explicitly categorized business_outcome /
    recoverable / hard_failure, per the assignment's core distinction. The
    replay engine consults this list before treating a non-happy-path page
    as a crash.
  - risk_level lives on both the artifact (max of its steps) and each step,
    so a reviewer/agent can see exactly which action is irreversible.
  - approval_state gates unattended replay of any artifact containing a
    risky step (see safety/policy.py).
  - Secrets are never stored as literal values -- see SecretRef.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from enum import Enum
from typing import Literal, Optional, Union

from pydantic import BaseModel, Field, model_validator

SCHEMA_VERSION = "1.0"

ParamType = Literal["string", "number", "enum"]
RiskLevel = Literal["safe", "risky"]
ApprovalState = Literal["draft", "approved"]
ActionType = Literal["navigate", "click", "type", "select", "extract", "assert_checkpoint"]
OutcomeCategory = Literal["business_outcome", "recoverable", "hard_failure"]


class InputParameter(BaseModel):
    name: str
    type: ParamType
    required: bool = True
    description: str = ""
    example: Optional[str] = None
    enum_values: Optional[list[str]] = None


class OutputField(BaseModel):
    name: str
    type: ParamType = "string"
    description: str = ""
    locator: "LocatorSpec"
    extraction: Literal["text", "value"] = "text"


class LocatorCandidate(BaseModel):
    strategy: Literal["role_name", "label", "text", "css_id", "css_nth"]
    confidence: float = 0.5
    role: Optional[str] = None
    name: Optional[str] = None
    label: Optional[str] = None
    text: Optional[str] = None
    id: Optional[str] = None
    tag: Optional[str] = None
    nth: Optional[int] = None


class LocatorSpec(BaseModel):
    """An ordered set of candidate strategies for locating one element,
    ranked from most to least robust. Replay tries them in order."""
    candidates: list[LocatorCandidate] = Field(default_factory=list)

    @property
    def primary(self) -> Optional[LocatorCandidate]:
        return self.candidates[0] if self.candidates else None


class SecretRef(BaseModel):
    """A reference to a secret resolved from the replay runtime's environment
    at execution time. Never a literal value. Never logged."""
    env_var: str


class Step(BaseModel):
    step_id: str
    action: ActionType
    description: str = ""
    locator: Optional[LocatorSpec] = None
    # value may reference {{param_name}} placeholders, or be a SecretRef for
    # credential fields. Mutually exclusive with `value` when action=navigate
    # and using `url_template`.
    value: Optional[Union[str, SecretRef]] = None
    url_template: Optional[str] = None
    risk_level: RiskLevel = "safe"
    requires_confirmation: bool = False
    wait_after_ms: int = 0

    @model_validator(mode="after")
    def _check_shape(self):
        if self.action in ("click", "type", "select", "extract") and self.locator is None:
            raise ValueError(f"step {self.step_id}: action {self.action} requires a locator")
        if self.action == "navigate" and not self.url_template:
            raise ValueError(f"step {self.step_id}: navigate requires url_template")
        return self


class OutcomeDetector(BaseModel):
    type: Literal["text_visible", "url_matches"]
    pattern: str


class ErrorPattern(BaseModel):
    name: str
    category: OutcomeCategory
    detect: OutcomeDetector
    message_template: str = ""
    retry_max_attempts: int = 0
    retry_backoff_ms: int = 500
    recovery_action: Optional[str] = None  # step_id to jump to, for 'recoverable' patterns


class Checkpoint(BaseModel):
    name: str
    type: Literal["text_visible", "url_matches"]
    pattern: str
    timeout_ms: int = 6000


class TargetSpec(BaseModel):
    app_id: str
    base_url: str
    vendor_product: Optional[str] = None   # e.g. "meridian-core" -- for cross-tenant reuse
    tenant_id: Optional[str] = None        # None = tenant-agnostic "base" artifact


class AllowlistSpec(BaseModel):
    allowed_domains: list[str]
    allowed_route_prefixes: list[str] = Field(default_factory=list)
    allowed_actions: list[ActionType] = Field(
        default_factory=lambda: ["navigate", "click", "type", "select", "extract", "assert_checkpoint"]
    )


class Provenance(BaseModel):
    discovery_run_id: str
    created_at: str
    model: str
    notes: str = ""


class CapabilityArtifact(BaseModel):
    schema_version: str = SCHEMA_VERSION
    artifact_id: str
    name: str
    version: str = "1.0.0"
    description: str = ""

    target: TargetSpec
    provenance: Provenance

    risk_level: RiskLevel = "safe"
    approval_state: ApprovalState = "draft"

    input_parameters: list[InputParameter] = Field(default_factory=list)
    required_secrets: list[str] = Field(default_factory=list)  # env var names resolved at replay time
    steps: list[Step] = Field(default_factory=list)
    outputs: list[OutputField] = Field(default_factory=list)
    success_checkpoints: list[Checkpoint] = Field(default_factory=list)
    error_taxonomy: list[ErrorPattern] = Field(default_factory=list)
    allowlist: AllowlistSpec

    extends: Optional[str] = None            # base_artifact_id@version, for tenant specialization
    overrides: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def _derive_risk_level(self):
        if any(s.risk_level == "risky" for s in self.steps):
            self.risk_level = "risky"
        return self

    def redacted_dict(self) -> dict:
        """What's safe to log/display -- secrets are never serialized as literals
        in the first place (SecretRef), so this mostly documents that guarantee
        and additionally masks example values that look like PII."""
        d = self.model_dump()
        for p in d.get("input_parameters", []):
            if p.get("example") and re.search(r"\d{4,}", str(p["example"])):
                p["example"] = re.sub(r"\d", "#", str(p["example"]))
        return d


def new_artifact_id() -> str:
    import uuid
    return f"cap_{uuid.uuid4().hex[:12]}"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
