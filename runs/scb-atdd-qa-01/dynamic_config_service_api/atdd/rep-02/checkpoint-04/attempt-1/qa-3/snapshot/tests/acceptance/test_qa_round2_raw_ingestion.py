"""QA round 1 (schema checkpoint) regressions.

QA's raw-ingestion error scenarios post create-version bodies that carry an
``"activate": true`` field alongside ``raw_config``/``raw_format``. The
delivered server rejected the whole body with ``400 invalid_input`` ("unknown
fields in body: activate") before ever looking at the raw content, so the
expected raw-ingestion errors (415 / 422) were never produced.

QA's "yaml non string key" scenario expects ``details.reason ==
"yaml_feature_not_allowed"``: the spec lists "mapping keys must be strings"
among the YAML restrictions whose violation yields that reason.
"""

SCOPE = {"env": "prod", "app": "billing"}


def _raw_create(client, name, raw, fmt, **extra):
    body = {"scope": SCOPE, "raw_config": raw, "raw_format": fmt}
    body.update(extra)
    return client.post("/v1/configs/%s" % name, body)


def _assert_error(r, status, code):
    assert r.status == status, r
    assert r.json["error"]["code"] == code, r


def test_activate_field_accepted_with_valid_raw_config(client, uid):
    r = _raw_create(client, uid, '{"a": 1}', "json", activate=True)
    assert r.status == 201, r
    assert r.json["version"] == 1, r
    # checkpoint 3: no request may activate immediately; it stays a draft
    assert r.json["active"] is False, r
    client.activate_via_proposal(uid, SCOPE, 1)
    r = client.resolve(uid, SCOPE)
    assert r.status == 200, r
    assert r.json["resolved_config"] == {"a": 1}, r


def test_unsupported_raw_format_with_activate(client, uid):
    r = _raw_create(client, uid, "a = 1", "ini", activate=True)
    _assert_error(r, 415, "unsupported_format")


def test_yaml_anchors_not_allowed_with_activate(client, uid):
    raw = "base: &b\n  x: 1\nother: *b\n"
    r = _raw_create(client, uid, raw, "yaml", activate=True)
    _assert_error(r, 422, "unprocessable")
    assert r.json["error"]["details"]["reason"] == "yaml_feature_not_allowed", r


def test_toml_datetime_rejected_with_activate(client, uid):
    raw = "when = 1979-05-27T07:32:00Z\n"
    r = _raw_create(client, uid, raw, "toml", activate=True)
    _assert_error(r, 422, "unprocessable")
    assert r.json["error"]["details"]["reason"] == "non_json_type", r


def test_raw_json_array_root_with_activate(client, uid):
    r = _raw_create(client, uid, "[1, 2, 3]", "json", activate=True)
    _assert_error(r, 422, "unprocessable")


def test_yaml_non_string_key_reason(client, uid):
    r = _raw_create(client, uid, "1: one\nname: x\n", "yaml")
    _assert_error(r, 422, "unprocessable")
    assert r.json["error"]["details"]["reason"] == "yaml_feature_not_allowed", r


def test_yaml_non_string_key_reason_with_activate(client, uid):
    r = _raw_create(client, uid, "true: yes\n", "yaml", activate=True)
    _assert_error(r, 422, "unprocessable")
    assert r.json["error"]["details"]["reason"] == "yaml_feature_not_allowed", r
