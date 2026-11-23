"""Acceptance tests for QA round 3 findings on checkpoint 4 (regressions).

QA scenario "gjson invalid json render error" got a 200: gJsonPath on a body
that is not valid JSON must be a template render error (reply is not 200),
whatever the first character of the body is. The current code only raises
when the body starts with `{`, `[` or `"` and returns "" for other text.
"""
import pytest

MEM_ENV = {"HM_REDIS_TYPE": "memory"}


def _mock_yaml(template):
    return (
        "- key: g\n  kind: Behavior\n  expect:\n    http:\n"
        "      method: POST\n      path: /g\n"
        "  actions:\n    - reply_http:\n        status_code: 200\n"
        "        headers:\n          Content-Type: text/plain\n"
        "        body: '%s'\n" % template.replace("'", "''")
    )


@pytest.mark.parametrize("body", [
    "not json",
    "invalid json",
    "this is not json at all",
    "a=1&b=2",
    "<xml/>",
])
def test_gjson_on_non_json_text_is_render_error(start_server, body):
    srv = start_server({"g.yaml": _mock_yaml('[{{ gJsonPath "a" .HTTPBody }}]MARK')},
                       env=dict(MEM_ENV))
    r = srv.request("POST", "/g", body=body.encode("utf-8"),
                    headers={"Content-Type": "application/json"})
    assert r.status != 200, (r.status, r.text)
    assert "MARK" not in r.text


def test_gjson_on_valid_json_still_renders(start_server):
    srv = start_server({"g.yaml": _mock_yaml('[{{ gJsonPath "a" .HTTPBody }}]')},
                       env=dict(MEM_ENV))
    r = srv.request("POST", "/g", body=b'{"a": "x"}',
                    headers={"Content-Type": "application/json"})
    assert r.status == 200, r.text
    assert r.text == "[x]"
