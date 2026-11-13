"""Acceptance tests: templates directory hot reload and CORS middleware."""
import json
import textwrap
import time

RELOAD_WINDOW = 20  # seconds; generous upper bound for change visibility


def _mock(key, path, body, method="GET", headers=None):
    return {
        "key": key,
        "expect": {"http": {"method": method, "path": path}},
        "actions": [{"reply_http": {
            "status_code": 200,
            "headers": headers or {"Content-Type": "text/plain"},
            "body": body,
        }}],
    }


def _wait_until(fn, timeout=RELOAD_WINDOW):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(0.1)
    return fn()


def _write(path, mocks):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmpwrite")
    tmp.write_text(json.dumps(mocks))
    tmp.replace(path)


# ---------------------------------------------------------------------------
# Hot reload
# ---------------------------------------------------------------------------

def test_hot_reload_default_edit_becomes_visible(hmock, tmp_path):
    s = hmock({"a.yaml": json.dumps([_mock("a", "/a", "v1")])})
    assert s.request("GET", "/a")[::2] == (200, "v1")
    _write(tmp_path / "templates" / "a.yaml", [_mock("a", "/a", "v2")])
    assert _wait_until(lambda: s.request("GET", "/a")[::2] == (200, "v2"))


def test_hot_reload_creation_becomes_visible(hmock, tmp_path):
    s = hmock({"a.yaml": json.dumps([_mock("a", "/a", "A")])},
              env_extra={"HM_TEMPLATES_DIR_HOT_RELOAD": "true"})
    assert s.request("GET", "/new")[0] == 404
    _write(tmp_path / "templates" / "sub" / "new.yaml", [_mock("n", "/new", "fresh")])
    assert _wait_until(lambda: s.request("GET", "/new")[::2] == (200, "fresh"))
    assert s.request("GET", "/a")[::2] == (200, "A")


def test_hot_reload_deletion_becomes_visible(hmock, tmp_path):
    s = hmock({
        "a.yaml": json.dumps([_mock("a", "/a", "A")]),
        "b.yaml": json.dumps([_mock("b", "/b", "B")]),
    }, env_extra={"HM_TEMPLATES_DIR_HOT_RELOAD": "true"})
    assert s.request("GET", "/b")[::2] == (200, "B")
    (tmp_path / "templates" / "b.yaml").unlink()
    assert _wait_until(lambda: s.request("GET", "/b")[0] == 404)
    assert s.request("GET", "/a")[::2] == (200, "A")


def test_hot_reload_keeps_admin_api_mocks(hmock, tmp_path):
    s = hmock({"a.yaml": json.dumps([_mock("a", "/a", "v1")])})
    assert s.wait_admin()
    st, _, _ = s.admin("POST", "/api/v1/templates", body=[_mock("api", "/api", "from-api")])
    assert st == 200
    assert _wait_until(lambda: s.request("GET", "/api")[::2] == (200, "from-api"))
    _write(tmp_path / "templates" / "a.yaml", [_mock("a", "/a", "v2")])
    assert _wait_until(lambda: s.request("GET", "/a")[::2] == (200, "v2"))
    assert s.request("GET", "/api")[::2] == (200, "from-api")


def test_hot_reload_disabled_ignores_filesystem_edits(hmock, tmp_path):
    s = hmock({
        "a.yaml": json.dumps([_mock("a", "/a", "v1")]),
        "b.yaml": json.dumps([_mock("b", "/b", "B")]),
    }, env_extra={"HM_TEMPLATES_DIR_HOT_RELOAD": "false",
                  "HM_ADMIN_RELOAD_INTERVAL": "0.2"})
    assert s.request("GET", "/a")[::2] == (200, "v1")
    tdir = tmp_path / "templates"
    _write(tdir / "a.yaml", [_mock("a", "/a", "v2")])
    _write(tdir / "c.yaml", [_mock("c", "/c", "C")])
    (tdir / "b.yaml").unlink()
    time.sleep(3)
    assert s.request("GET", "/a")[::2] == (200, "v1")
    assert s.request("GET", "/b")[::2] == (200, "B")
    assert s.request("GET", "/c")[0] == 404


def test_hot_reload_disabled_admin_mutations_still_visible(hmock):
    s = hmock({"a.yaml": json.dumps([_mock("a", "/a", "v1")])},
              env_extra={"HM_TEMPLATES_DIR_HOT_RELOAD": "false"})
    assert s.wait_admin()
    st, _, _ = s.admin("POST", "/api/v1/templates", body=[_mock("api", "/api", "from-api")])
    assert st == 200
    assert _wait_until(lambda: s.request("GET", "/api")[::2] == (200, "from-api"))
    st, _, _ = s.admin("DELETE", "/api/v1/templates/api")
    assert st == 204
    assert _wait_until(lambda: s.request("GET", "/api")[0] == 404)
    assert s.request("GET", "/a")[::2] == (200, "v1")


# ---------------------------------------------------------------------------
# CORS
# ---------------------------------------------------------------------------

CORS = {
    "access-control-allow-origin": "*",
    "access-control-allow-methods": "*",
    "access-control-allow-headers": "*",
    "access-control-allow-credentials": "true",
}
CORS_ON = {"HM_CORS_ENABLED": "true"}


def _has_cors(headers):
    return all(headers.get(k) == v for k, v in CORS.items())


def test_cors_disabled_by_default(hmock):
    s = hmock({"a.yaml": json.dumps([_mock("a", "/a", "A")])})
    status, headers, body = s.request("GET", "/a")
    assert (status, body) == (200, "A")
    for k in CORS:
        assert k not in headers
    status, headers, _ = s.request("OPTIONS", "/a")
    assert status == 404
    for k in CORS:
        assert k not in headers


def test_cors_headers_on_matched_response(hmock):
    s = hmock({"a.yaml": json.dumps([_mock("a", "/a", "A", headers={"X-Own": "1"})])},
              env_extra=CORS_ON)
    status, headers, body = s.request("GET", "/a")
    assert (status, body) == (200, "A")
    assert headers["x-own"] == "1"
    assert _has_cors(headers)


def test_cors_headers_on_unmatched_response(hmock):
    s = hmock({"a.yaml": json.dumps([_mock("a", "/a", "A")])}, env_extra=CORS_ON)
    status, headers, _ = s.request("GET", "/nope")
    assert status == 404
    assert _has_cors(headers)


def test_cors_unmatched_options_is_preflight(hmock):
    s = hmock({"a.yaml": json.dumps([_mock("a", "/a", "A", method="POST")])},
              env_extra=CORS_ON)
    for path in ("/a", "/anything/else"):
        status, headers, body = s.request("OPTIONS", path, headers={
            "Origin": "http://example.test",
            "Access-Control-Request-Method": "POST",
        })
        assert status == 200
        assert body == ""
        assert headers.get("content-length", "0") == "0"
        assert _has_cors(headers)


def test_cors_explicit_options_mock_wins(hmock):
    s = hmock({"a.yaml": json.dumps([
        _mock("opt", "/a", "explicit-options", method="OPTIONS"),
    ])}, env_extra=CORS_ON)
    status, headers, body = s.request("OPTIONS", "/a")
    assert (status, body) == (200, "explicit-options")
    assert _has_cors(headers)


def test_cors_mock_defined_header_wins(hmock):
    s = hmock({"a.yaml": json.dumps([
        _mock("a", "/a", "A", headers={
            "Content-Type": "text/plain",
            "Access-Control-Allow-Origin": "http://only.me",
            "Access-Control-Allow-Methods": "GET",
        }),
    ])}, env_extra=CORS_ON)
    conn_status, headers, body = s.request("GET", "/a")
    assert (conn_status, body) == (200, "A")
    assert headers["access-control-allow-origin"] == "http://only.me"
    assert headers["access-control-allow-methods"] == "GET"
    assert headers["access-control-allow-headers"] == "*"
    assert headers["access-control-allow-credentials"] == "true"


def test_cors_disabled_keeps_mock_defined_cors_headers(hmock):
    s = hmock({"a.yaml": json.dumps([
        _mock("a", "/a", "A", headers={"Access-Control-Allow-Origin": "http://x.test"}),
    ])}, env_extra={"HM_CORS_ENABLED": "false"})
    status, headers, _ = s.request("GET", "/a")
    assert status == 200
    assert headers["access-control-allow-origin"] == "http://x.test"
    assert "access-control-allow-credentials" not in headers
