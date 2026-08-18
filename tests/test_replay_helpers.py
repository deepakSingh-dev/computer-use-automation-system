import pytest

from artifact.schema import CapabilityArtifact, InputParameter
from replay.engine import ReplayValidationError, _render, _url_loosely_matches, validate_params


def test_render_substitutes_param():
    out = _render("{{member_id}}", {"member_id": "55021"}, {})
    assert out == "55021"


def test_render_substitutes_secret_ref_dict():
    out = _render({"env_var": "OP_USER"}, {}, {"OP_USER": "operator1"})
    assert out == "operator1"


def test_render_missing_param_raises():
    with pytest.raises(ReplayValidationError):
        _render("{{missing}}", {}, {})


def test_render_missing_secret_raises():
    with pytest.raises(ReplayValidationError):
        _render({"env_var": "NOT_SET"}, {}, {})


def test_validate_params_rejects_missing_required():
    artifact = CapabilityArtifact.model_construct(
        input_parameters=[InputParameter(name="member_id", type="string", required=True)]
    )
    with pytest.raises(ReplayValidationError):
        validate_params(artifact, {})


def test_validate_params_rejects_non_numeric_for_number_type():
    artifact = CapabilityArtifact.model_construct(
        input_parameters=[InputParameter(name="deposit_amount", type="number", required=True)]
    )
    with pytest.raises(ReplayValidationError):
        validate_params(artifact, {"deposit_amount": "not-a-number"})


def test_url_loosely_matches_with_param_token():
    assert _url_loosely_matches(
        "http://127.0.0.1:5055/members/{{member_id}}",
        "http://127.0.0.1:5055/members/55021",
    )


def test_url_loosely_matches_rejects_wrong_path():
    assert not _url_loosely_matches(
        "http://127.0.0.1:5055/members/{{member_id}}",
        "http://127.0.0.1:5055/admin/panel",
    )
