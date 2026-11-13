"""Acceptance tests: templates directory hot reload and CORS middleware."""
import json
import time

RELOAD_TIMEOUT = 15.0  # generous upper bound for the reload window
QUIET_PERIOD = 3.0  # how long a disabled hot reload must keep ignoring edits

CORS = {
    "access-control-allow-origin": "*",
    "access-control-allow-methods": "*",
    "access-control-allow-headers": "*",
    "access-control-allow-credentials": "true",
}


def behavior(key, method, path, body, status=200, headers=None):
    h = {"Content-Type": "text/plain"}
    h.update(headers or {})
    return {
        "key": key,
        "expect": {"http": {"method": method, "path": path}},
        "actions": [{"reply_http": {"status_code": status, "headers": h, "body": body}}],
    }


def yaml_of(*behaviors):
    return json.dumps(list(behaviors), indent=2) + "\n"


def eventually(fn, pred, timeout=RELOAD_TIMEOUT):
    deadline = time.monotonic() + timeout
    while True:
        last = fn()
        if pred(last):
            return last
        if time.monotonic() > deadline:
            return last
        time.sleep(0.1)


def wait_body(s, path, status, text=None):
    r = eventually(lambda: s.get(path),
                   lambda r: r.status == status and (text is None or r.text == text))
    assert r.status == status, (path, r.status, r.text)
    if text is not None:
        assert r.text == text, (path, r.text)
    return r


def tdir(s):
    return s.base / "mocks"


# ---------------------------------------------------------------------------
# Hot reload
# ---------------------------------------------------------------------------


def test_hot_reload_default_new_file_becomes_visible(start_server):
    s = start_server({"a.yaml": yaml_of(behavior("a", "GET", "/a", "A"))})
    assert s.get("/a").text == "A"
    assert s.get("/b").status == 404
    p = tdir(s) / "sub" / "b.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml_of(behavior("b", "GET", "/b", "B")))
    wait_body(s, "/b", 200, "B")
    assert s.get("/a").text == "A"


def test_hot_reload_edit_becomes_visible(start_server):
    s = start_server({"a.yaml": yaml_of(behavior("a", "GET", "/a", "old"))},
                     env={"HM_TEMPLATES_DIR_HOT_RELOAD": "true"})
    assert s.get("/a").text == "old"
    (tdir(s) / "a.yaml").write_text(yaml_of(behavior("a", "GET", "/a", "new-and-longer")))
    wait_body(s, "/a", 200, "new-and-longer")


def test_hot_reload_deletion_becomes_visible(start_server):
    s = start_server({
        "a.yaml": yaml_of(behavior("a", "GET", "/a", "A")),
        "b.yaml": yaml_of(behavior("b", "GET", "/b", "B")),
    })
    assert s.get("/b").text == "B"
    (tdir(s) / "b.yaml").unlink()
    wait_body(s, "/b", 404)
    assert s.get("/a").text == "A"


def test_hot_reload_edit_of_referenced_body_file(start_server):
    mock = {
        "key": "f",
        "expect": {"http": {"method": "GET", "path": "/f"}},
        "actions": [{"reply_http": {"status_code": 200, "body_from_file": "bodies/f.txt"}}],
    }
    s = start_server({"m.yaml": yaml_of(mock), "bodies/f.txt": "first"})
    assert s.get("/f").text == "first"
    (tdir(s) / "bodies" / "f.txt").write_text("second-version")
    wait_body(s, "/f", 200, "second-version")


def test_hot_reload_disabled_ignores_edits_creations_deletions(start_server):
    s = start_server({
        "a.yaml": yaml_of(behavior("a", "GET", "/a", "old")),
        "b.yaml": yaml_of(behavior("b", "GET", "/b", "B")),
    }, env={"HM_TEMPLATES_DIR_HOT_RELOAD": "false"})
    assert s.get("/a").text == "old"
    (tdir(s) / "a.yaml").write_text(yaml_of(behavior("a", "GET", "/a", "new-and-longer")))
    (tdir(s) / "c.yaml").write_text(yaml_of(behavior("c", "GET", "/c", "C")))
    (tdir(s) / "b.yaml").unlink()
    deadline = time.monotonic() + QUIET_PERIOD
    while time.monotonic() < deadline:
        assert s.get("/a").text == "old"
        assert s.get("/b").text == "B"
        assert s.get("/c").status == 404
        time.sleep(0.2)


def test_hot_reload_disabled_admin_mutations_still_visible(start_server):
    s = start_server({"a.yaml": yaml_of(behavior("a", "GET", "/a", "A"))},
                     env={"HM_TEMPLATES_DIR_HOT_RELOAD": "false"}, wait_admin=True)
    body = json.dumps([behavior("api", "GET", "/api", "from-api")]).encode()
    r = s.request("POST", "/api/v1/templates", body=body,
                  headers={"Content-Type": "application/json"}, port=s.admin_port)
    assert 200 <= r.status < 300, r.text
    wait_body(s, "/api", 200, "from-api")
    assert s.get("/a").text == "A"


def test_hot_reload_disabled_restart_picks_up_edits(start_server):
    s = start_server({"a.yaml": yaml_of(behavior("a", "GET", "/a", "old"))},
                     env={"HM_TEMPLATES_DIR_HOT_RELOAD": "false"})
    assert s.get("/a").text == "old"
    (tdir(s) / "a.yaml").write_text(yaml_of(behavior("a", "GET", "/a", "new")))
    s.stop()
    s2 = start_server({}, env={"HM_TEMPLATES_DIR_HOT_RELOAD": "false"}, reuse_base=s.base)
    assert s2.get("/a").text == "new"


# ---------------------------------------------------------------------------
# CORS
# ---------------------------------------------------------------------------


def assert_cors(r):
    for k, v in CORS.items():
        assert r.headers.get(k) == v, (k, r.headers)


def test_cors_disabled_by_default(start_server):
    s = start_server({"a.yaml": yaml_of(behavior("a", "GET", "/a", "A"))})
    r = s.get("/a")
    assert r.text == "A"
    for k in CORS:
        assert k not in r.headers, (k, r.headers)


def test_cors_disabled_unmatched_options_not_200(start_server):
    s = start_server({"a.yaml": yaml_of(behavior("a", "GET", "/a", "A"))})
    r = s.request("OPTIONS", "/a")
    assert r.status != 200
    assert "access-control-allow-origin" not in r.headers


def test_cors_headers_on_matched_response(start_server):
    s = start_server({"a.yaml": yaml_of(behavior("a", "GET", "/a", "A"))},
                     env={"HM_CORS_ENABLED": "true"})
    r = s.get("/a")
    assert (r.status, r.text) == (200, "A")
    assert_cors(r)


def test_cors_headers_on_post_and_unmatched_404(start_server):
    s = start_server({"a.yaml": yaml_of(behavior("p", "POST", "/p", "P", status=201))},
                     env={"HM_CORS_ENABLED": "true"})
    r = s.request("POST", "/p", body=b"x")
    assert (r.status, r.text) == (201, "P")
    assert_cors(r)
    r = s.get("/missing")
    assert r.status == 404
    assert_cors(r)


def test_cors_unmatched_options_is_preflight(start_server):
    s = start_server({"a.yaml": yaml_of(behavior("a", "GET", "/a", "A"))},
                     env={"HM_CORS_ENABLED": "true"})
    for path in ("/a", "/anything/else"):
        r = s.request("OPTIONS", path, headers={
            "Origin": "http://example.test",
            "Access-Control-Request-Method": "GET",
        })
        assert r.status == 200, (path, r.status, r.text)
        assert r.body == b""
        assert_cors(r)


def test_cors_explicit_options_mock_wins(start_server):
    s = start_server({"a.yaml": yaml_of(
        behavior("opt", "OPTIONS", "/o", "custom-options", status=202))},
        env={"HM_CORS_ENABLED": "true"})
    r = s.request("OPTIONS", "/o")
    assert (r.status, r.text) == (202, "custom-options")
    assert_cors(r)


def test_explicit_options_mock_works_without_cors(start_server):
    s = start_server({"a.yaml": yaml_of(
        behavior("opt", "OPTIONS", "/o", "custom-options", status=202))})
    r = s.request("OPTIONS", "/o")
    assert (r.status, r.text) == (202, "custom-options")


def test_cors_mock_defined_header_wins(start_server):
    s = start_server({"a.yaml": yaml_of(behavior(
        "a", "GET", "/a", "A",
        headers={"Access-Control-Allow-Origin": "http://only.test",
                 "Access-Control-Allow-Methods": "GET"}))},
        env={"HM_CORS_ENABLED": "true"})
    r = s.get("/a")
    assert r.text == "A"
    assert r.headers.get("access-control-allow-origin") == "http://only.test"
    assert r.headers.get("access-control-allow-methods") == "GET"
    assert r.headers.get("access-control-allow-headers") == "*"
    assert r.headers.get("access-control-allow-credentials") == "true"


def test_cors_mock_headers_kept_when_disabled(start_server):
    s = start_server({"a.yaml": yaml_of(behavior(
        "a", "GET", "/a", "A", headers={"Access-Control-Allow-Origin": "http://only.test"}))})
    r = s.get("/a")
    assert r.headers.get("access-control-allow-origin") == "http://only.test"
    assert "access-control-allow-credentials" not in r.headers
