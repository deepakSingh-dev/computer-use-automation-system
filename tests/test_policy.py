import pytest

from common.surface import PolicyViolation
from safety.policy import AllowlistPolicy, PolicyGuard, classify_risk, redact


def test_allowlist_blocks_disallowed_domain():
    policy = AllowlistPolicy(allowed_domains=["127.0.0.1"])
    guard = PolicyGuard(policy)
    with pytest.raises(PolicyViolation):
        guard.check("navigate", target_url="https://evil.example.com/steal")


def test_allowlist_allows_permitted_domain():
    policy = AllowlistPolicy(allowed_domains=["127.0.0.1"])
    guard = PolicyGuard(policy)
    guard.check("navigate", target_url="http://127.0.0.1:5055/members/search")  # should not raise


def test_allowlist_blocks_disallowed_route():
    policy = AllowlistPolicy(allowed_domains=["127.0.0.1"], allowed_route_prefixes=["/members"])
    guard = PolicyGuard(policy)
    with pytest.raises(PolicyViolation):
        guard.check("navigate", target_url="http://127.0.0.1:5055/admin/wipe-database")


def test_allowlist_blocks_disallowed_action_type():
    policy = AllowlistPolicy(allowed_domains=["127.0.0.1"], allowed_actions=["navigate", "click"])
    guard = PolicyGuard(policy)
    with pytest.raises(PolicyViolation):
        guard.check("type", url="http://127.0.0.1:5055/x")


def test_classify_risk_flags_confirm_and_delete():
    assert classify_risk("Confirm and Open Account", "click") == "risky"
    assert classify_risk("Delete Record", "click") == "risky"
    assert classify_risk("Member ID", "type") == "safe"
    assert classify_risk("Back to Member Lookup", "click") == "safe"


def test_classify_risk_does_not_flag_generic_form_submission():
    # "Submit" is a generic form-submission label (used here for a read-only
    # search), not evidence of a mutating action -- regression test for a
    # real false positive caught during development (see REPORT.md sec 6/2).
    assert classify_risk("Submit", "click") == "safe"


def test_classify_risk_does_not_flag_navigation_to_a_form():
    # Navigating TO the "open new sub-account" form doesn't mutate anything;
    # only the eventual "Confirm and Open Account" submission does.
    assert classify_risk("Open New Sub-Account", "click") == "safe"


def test_classify_risk_navigate_and_extract_always_safe():
    assert classify_risk("Confirm and Delete Everything", "navigate") == "safe"
    assert classify_risk("Confirm and Delete Everything", "extract") == "safe"


def test_redact_masks_secret_field_name():
    assert redact("hunter2", field_name="password") == "***REDACTED***"


def test_redact_masks_long_digit_sequences():
    out = redact("Member ID 5502199", field_name="")
    assert "5502199" not in out
    assert out.startswith("Member ID 55")
