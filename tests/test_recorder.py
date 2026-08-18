from agent.recorder import _canonicalize_url, _infer_type, _literal_to_param_token


def test_literal_to_param_token_exact_match():
    params = {"member_id": "55021", "account_type": "Savings"}
    templated, used = _literal_to_param_token("55021", params)
    assert templated == "{{member_id}}"
    assert used == "member_id"


def test_literal_to_param_token_no_match_passes_through():
    params = {"member_id": "55021"}
    templated, used = _literal_to_param_token("some other text", params)
    assert templated == "some other text"
    assert used is None


def test_infer_type_number_vs_string():
    assert _infer_type("150.00") == "number"
    assert _infer_type("55021") == "number"
    assert _infer_type("Savings") == "string"


def test_canonicalize_url_replaces_path_segment():
    params = {"member_id": "55021"}
    out = _canonicalize_url("http://127.0.0.1:5055/members/55021", params)
    assert out == "http://127.0.0.1:5055/members/{{member_id}}"


def test_canonicalize_url_no_match_unchanged():
    params = {"member_id": "999"}
    out = _canonicalize_url("http://127.0.0.1:5055/members/55021", params)
    assert out == "http://127.0.0.1:5055/members/55021"
