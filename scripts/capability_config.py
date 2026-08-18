"""
Everything specific to the "open_subaccount" capability lives here: the goal
text given to the discovery agent, the parameter/secret mapping used to
parameterize the recorded trace, the allowlist, and the error taxonomy.

The error taxonomy is deliberately hand-authored, not derived from the
discovery trace -- a single happy-path run never observes the not-found /
validation / restricted states. This is the same thing a human reviewer
would add when turning a recording into a production capability. See
REPORT.md "Determinism & error handling".
"""
from artifact.schema import AllowlistSpec, ErrorPattern, OutcomeDetector

APP_BASE_URL = "http://127.0.0.1:5055"
START_URL = f"{APP_BASE_URL}/login?next=/members/search"

DEFAULT_MEMBER_ID = "55021"
DEFAULT_ACCOUNT_TYPE = "Savings"
DEFAULT_DEPOSIT = "150.00"
OPERATOR_USERNAME = "operator1"
OPERATOR_PASSWORD = "demo-pass"

GOAL = (
    f"Sign in as the operator using the exact credentials you're given. "
    f"Then look up member {DEFAULT_MEMBER_ID}. Open a new sub-account of type "
    f"'{DEFAULT_ACCOUNT_TYPE}' with an initial deposit of ${DEFAULT_DEPOSIT}, and carry it "
    f"all the way through to the confirmation screen that shows a confirmation number. "
    f"Extract the confirmation number as an output named 'confirmation_number' before finishing. "
    f"\n\nCredentials -- Operator ID: {OPERATOR_USERNAME}  Password: {OPERATOR_PASSWORD}"
)

PARAMS = {
    "member_id": DEFAULT_MEMBER_ID,
    "account_type": DEFAULT_ACCOUNT_TYPE,
    "deposit_amount": DEFAULT_DEPOSIT,
}
SECRET_PARAMS = {
    "operator_username": OPERATOR_USERNAME,
    "operator_password": OPERATOR_PASSWORD,
}
SECRET_ENV_MAP = {
    "operator_username": "MERIDIAN_OPERATOR_USERNAME",
    "operator_password": "MERIDIAN_OPERATOR_PASSWORD",
}


def allowlist() -> AllowlistSpec:
    return AllowlistSpec(
        allowed_domains=["127.0.0.1"],
        allowed_route_prefixes=["/login", "/members", "/logout"],
        allowed_actions=["navigate", "click", "type", "select", "extract", "assert_checkpoint"],
    )


def error_taxonomy() -> list[ErrorPattern]:
    return [
        ErrorPattern(
            name="member_not_found",
            category="business_outcome",
            detect=OutcomeDetector(type="text_visible", pattern="No member record found"),
            message_template="No member record exists for the supplied member ID.",
        ),
        ErrorPattern(
            name="deposit_below_minimum",
            category="business_outcome",
            detect=OutcomeDetector(type="text_visible", pattern="Initial deposit must be at least"),
            message_template="The requested initial deposit is below the institution's minimum.",
        ),
        ErrorPattern(
            name="restricted_requires_supervisor",
            category="hard_failure",
            detect=OutcomeDetector(type="text_visible", pattern="requires supervisor authorization"),
            message_template="Member record is flagged RESTRICTED; supervisor override is required before this "
                              "capability can proceed.",
        ),
    ]
