import pytest
from pydantic import ValidationError

from artifact.schema import (
    AllowlistSpec, CapabilityArtifact, LocatorCandidate, LocatorSpec, Provenance,
    Step, TargetSpec,
)


def _base_kwargs(**overrides):
    kwargs = dict(
        artifact_id="cap_test",
        name="test_capability",
        target=TargetSpec(app_id="a", base_url="http://x"),
        provenance=Provenance(discovery_run_id="d1", created_at="2026-01-01T00:00:00Z", model="m"),
        allowlist=AllowlistSpec(allowed_domains=["x"]),
    )
    kwargs.update(overrides)
    return kwargs


def test_click_step_requires_locator():
    with pytest.raises(ValidationError):
        Step(step_id="s1", action="click")  # no locator -> invalid


def test_navigate_step_requires_url_template():
    with pytest.raises(ValidationError):
        Step(step_id="s1", action="navigate")  # no url_template -> invalid


def test_valid_click_step():
    step = Step(
        step_id="s1", action="click",
        locator=LocatorSpec(candidates=[LocatorCandidate(strategy="role_name", role="button", name="Submit")]),
    )
    assert step.risk_level == "safe"


def test_artifact_risk_level_derives_from_steps():
    risky_step = Step(
        step_id="s1", action="click", risk_level="risky",
        locator=LocatorSpec(candidates=[LocatorCandidate(strategy="text", text="Confirm")]),
    )
    artifact = CapabilityArtifact(**_base_kwargs(steps=[risky_step]))
    assert artifact.risk_level == "risky"


def test_artifact_defaults_to_draft_and_safe():
    artifact = CapabilityArtifact(**_base_kwargs())
    assert artifact.approval_state == "draft"
    assert artifact.risk_level == "safe"


def test_locator_primary_is_first_candidate():
    loc = LocatorSpec(candidates=[
        LocatorCandidate(strategy="role_name", role="button", name="Submit", confidence=0.9),
        LocatorCandidate(strategy="css_nth", tag="button", nth=0, confidence=0.3),
    ])
    assert loc.primary.strategy == "role_name"


def test_round_trip_serialization():
    step = Step(
        step_id="s1", action="type",
        locator=LocatorSpec(candidates=[LocatorCandidate(strategy="label", label="Member ID")]),
        value="{{member_id}}",
    )
    artifact = CapabilityArtifact(**_base_kwargs(steps=[step]))
    dumped = artifact.model_dump_json()
    restored = CapabilityArtifact.model_validate_json(dumped)
    assert restored.steps[0].value == "{{member_id}}"
    assert restored.artifact_id == artifact.artifact_id
