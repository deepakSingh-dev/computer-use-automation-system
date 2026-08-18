"""
Safety & policy guardrails.

Every action the system takes -- during discovery (LLM-driven) or replay
(deterministic) -- passes through PolicyGuard.check() first. This is a single
enforcement point rather than something each caller has to remember to apply,
which matters because "the agent must not act outside [the allowlist]" is a
hard requirement, not a best-effort one.

Two separate concerns live here:
  1. AllowlistPolicy: WHERE the system is allowed to go and WHAT action types
     it's allowed to perform at all. A violation is a hard stop, no matter
     the context -- this is not something the LLM's judgment can override.
  2. Risk classification: WHICH actions are safe/reversible vs risky/
     irreversible. This doesn't block the action outright; it determines
     whether the action requires prior human approval (see artifact
     approval_state) before it can run unattended.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from common.surface import PolicyViolation

RISKY_NAME_PATTERNS = re.compile(
    r"\b(confirm|approve|delete|transfer|withdraw|close account|override|authorize)\b",
    re.IGNORECASE,
)


@dataclass
class AllowlistPolicy:
    allowed_domains: list[str]
    allowed_route_prefixes: list[str] = field(default_factory=list)
    allowed_actions: list[str] = field(default_factory=lambda: [
        "navigate", "click", "type", "select", "extract", "assert_checkpoint"
    ])

    def _domain_ok(self, url: str) -> bool:
        host = urlparse(url).hostname or ""
        return any(host == d or host.endswith("." + d) for d in self.allowed_domains)

    def _route_ok(self, url: str) -> bool:
        if not self.allowed_route_prefixes:
            return True
        path = urlparse(url).path or "/"
        return any(path.startswith(p) for p in self.allowed_route_prefixes)

    def check_navigation(self, url: str):
        if not self._domain_ok(url):
            raise PolicyViolation(f"navigation blocked: '{url}' is outside the allowed domain list {self.allowed_domains}")
        if not self._route_ok(url):
            raise PolicyViolation(f"navigation blocked: '{url}' is outside the allowed route prefixes {self.allowed_route_prefixes}")

    def check_action_type(self, action: str):
        if action not in self.allowed_actions:
            raise PolicyViolation(f"action type '{action}' is not in the allowlist {self.allowed_actions}")


class PolicyGuard:
    """Bound to a single run. Wraps an AllowlistPolicy and is what Surface
    implementations call on every action."""

    def __init__(self, policy: AllowlistPolicy):
        self.policy = policy
        self.violations: list[str] = []

    def check(self, action: str, url: str = "", target_url: str | None = None, **kwargs):
        self.policy.check_action_type(action)
        check_url = target_url or url
        if check_url:
            self.policy.check_navigation(check_url)


def classify_risk(accessible_name: str, action: str) -> str:
    """Heuristic risk classification for a candidate step, used by the
    recorder as a *default* that a human reviewer can override in the
    artifact. Deliberately conservative: anything that looks like it submits
    or mutates state is flagged risky."""
    if action in ("navigate", "extract"):
        return "safe"
    if RISKY_NAME_PATTERNS.search(accessible_name or ""):
        return "risky"
    return "safe"


_SECRET_KEY_PATTERN = re.compile(r"(password|passwd|ssn|token|secret|api[_-]?key)", re.IGNORECASE)
_ACCOUNT_NUMBER_PATTERN = re.compile(r"\b\d{5,}\b")


def redact(text: str, field_name: str = "") -> str:
    """Redact obvious secrets/PII before anything is written to a log or evidence file.
    Field name gets priority: anything matching a secret-like key is fully masked."""
    if _SECRET_KEY_PATTERN.search(field_name or ""):
        return "***REDACTED***"
    if text is None:
        return text
    return _ACCOUNT_NUMBER_PATTERN.sub(lambda m: m.group(0)[:2] + "#" * (len(m.group(0)) - 2), text)


def redact_deep(value, field_name: str = ""):
    """Recursive form of redact(), for structured log payloads.

    Redaction that only looks at top-level string fields is redaction you can
    defeat by nesting -- a replay logs its parameters as a dict, so member IDs
    reached disk unmasked until this existed. A secret-looking key masks its
    whole subtree, so {"credentials": {"password": ...}} can't leak either."""
    if _SECRET_KEY_PATTERN.search(field_name or ""):
        return "***REDACTED***"
    if isinstance(value, str):
        return redact(value, field_name=field_name)
    if isinstance(value, dict):
        return {k: redact_deep(v, field_name=k) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_deep(v, field_name=field_name) for v in value]
    return value
