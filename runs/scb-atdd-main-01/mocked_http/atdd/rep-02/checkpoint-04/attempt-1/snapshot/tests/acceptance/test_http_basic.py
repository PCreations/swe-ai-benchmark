import time

PING = """
- key: ping
  kind: Behavior
  expect:
    http:
      method: GET
      path: /ping
  actions:
    - reply_http:
        status_code: 200
        body: OK
        headers:
          Content-Type: text/plain
"""


def test_basic_get_ping(start_server):
    s = start_server({"ping.yaml": PING})
    r = s.get("/ping")
    assert r.status == 200
    assert r.body == b"OK"
    assert r.headers["content-type"] == "text/plain"
    assert r.headers["content-length"] == "2"


def test_unmatched_path_returns_404_not_found(start_server):
    s = start_server({"ping.yaml": PING})
    r = s.get("/nope")
    assert r.status == 404
    assert r.body == b"not found"


def test_method_mismatch_returns_404(start_server):
    s = start_server({"ping.yaml": PING})
    r = s.request("POST", "/ping", body=b"x")
    assert r.status == 404
    assert r.body == b"not found"


def test_default_content_type_json_and_content_length(start_server):
    y = """
- key: j
  expect:
    http:
      method: GET
      path: /json
  actions:
    - reply_http:
        status_code: 201
        body: '{"a": 1}'
"""
    s = start_server({"j.yaml": y})
    r = s.get("/json")
    assert r.status == 201
    assert r.body == b'{"a": 1}'
    assert r.headers["content-type"].startswith("application/json")
    assert r.headers["content-length"] == str(len(b'{"a": 1}'))


def test_empty_body_default(start_server):
    y = """
- key: e
  expect:
    http:
      method: DELETE
      path: /thing
  actions:
    - reply_http:
        status_code: 202
"""
    s = start_server({"e.yaml": y})
    r = s.request("DELETE", "/thing")
    assert r.status == 202
    assert r.body == b""
    assert r.headers.get("content-length") == "0"


def test_kind_defaults_when_omitted_and_post_method(start_server):
    y = """
- key: nokind
  expect:
    http:
      method: POST
      path: /submit
  actions:
    - reply_http:
        status_code: 200
        body: posted
"""
    s = start_server({"a.yaml": y})
    r = s.request("POST", "/submit", body=b"data")
    assert r.status == 200
    assert r.body == b"posted"


def test_custom_headers_rendered_as_templates(start_server):
    y = """
- key: h
  expect:
    http:
      method: GET
      path: /hdr
  actions:
    - reply_http:
        status_code: 200
        headers:
          X-Echo: '{{ .HTTPHeader.Get "X-In" | upper }}'
          X-Static: fixed
        body: ok
"""
    s = start_server({"h.yaml": y})
    r = s.get("/hdr", headers={"X-In": "hello"})
    assert r.status == 200
    assert r.headers["x-echo"] == "HELLO"
    assert r.headers["x-static"] == "fixed"
    assert r.headers["content-type"].startswith("application/json")


def test_path_params_match(start_server):
    y = """
- key: user
  expect:
    http:
      method: GET
      path: /api/v1/:id/resource
  actions:
    - reply_http:
        status_code: 200
        headers:
          Content-Type: text/plain
        body: '{{ .HTTPPath }}|{{ .HTTPQueryString }}'
"""
    s = start_server({"u.yaml": y})
    r = s.get("/api/v1/42/resource?foo=bar")
    assert r.status == 200
    assert r.text == "/api/v1/42/resource?foo=bar|foo=bar"
    r = s.get("/api/v1/abc/resource")
    assert r.status == 200
    assert r.text == "/api/v1/abc/resource|"
    assert s.get("/api/v1/42/other").status == 404
    assert s.get("/api/v1/42/resource/extra").status == 404


def test_first_matching_behavior_in_load_order_wins(start_server):
    y = """
- key: first
  expect:
    http:
      method: GET
      path: /dup
  actions:
    - reply_http:
        status_code: 200
        body: first
- key: second
  expect:
    http:
      method: GET
      path: /dup
  actions:
    - reply_http:
        status_code: 200
        body: second
"""
    s = start_server({"d.yaml": y})
    r = s.get("/dup")
    assert r.body == b"first"


def test_sleep_action_delays_reply(start_server):
    y = """
- key: slow
  expect:
    http:
      method: GET
      path: /slow
  actions:
    - sleep:
        duration: 400ms
    - reply_http:
        status_code: 200
        body: done
"""
    s = start_server({"s.yaml": y})
    t0 = time.monotonic()
    r = s.get("/slow")
    elapsed = time.monotonic() - t0
    assert r.status == 200
    assert r.body == b"done"
    assert elapsed >= 0.38


def test_sleep_duration_in_seconds(start_server):
    y = """
- key: slow1
  expect:
    http:
      method: GET
      path: /slow1
  actions:
    - sleep:
        duration: 1s
    - reply_http:
        status_code: 200
        body: done
"""
    s = start_server({"s.yaml": y})
    t0 = time.monotonic()
    r = s.get("/slow1")
    elapsed = time.monotonic() - t0
    assert r.status == 200
    assert elapsed >= 0.95


def test_recursive_scan_yaml_and_yml_ignores_other_ext(start_server):
    a = """
- key: a
  expect:
    http: {method: GET, path: /a}
  actions:
    - reply_http: {status_code: 200, body: A}
"""
    b = """
- key: b
  expect:
    http: {method: GET, path: /b}
  actions:
    - reply_http: {status_code: 200, body: B}
"""
    c = """
- key: c
  expect:
    http: {method: GET, path: /c}
  actions:
    - reply_http: {status_code: 200, body: C}
"""
    s = start_server({"a.yaml": a, "sub/deeper/b.yml": b, "sub/c.txt": c})
    assert s.get("/a").body == b"A"
    assert s.get("/b").body == b"B"
    assert s.get("/c").status == 404


def test_default_templates_dir(start_server):
    s = start_server({"p.yaml": PING}, use_default_dir=True)
    r = s.get("/ping")
    assert r.status == 200
    assert r.body == b"OK"


def test_duplicate_key_last_loaded_wins(start_server):
    y = """
- key: same
  expect:
    http: {method: GET, path: /same}
  actions:
    - reply_http: {status_code: 200, body: old}
- key: same
  expect:
    http: {method: GET, path: /same}
  actions:
    - reply_http: {status_code: 200, body: new}
"""
    s = start_server({"d.yaml": y})
    r = s.get("/same")
    assert r.status == 200
    assert r.body == b"new"


def test_duplicate_key_logs_warning(start_server):
    y = """
- key: same
  expect:
    http: {method: GET, path: /same}
  actions:
    - reply_http: {status_code: 200, body: old}
- key: same
  expect:
    http: {method: GET, path: /same2}
  actions:
    - reply_http: {status_code: 200, body: new}
"""
    s = start_server({"d.yaml": y})

    def has_warn(logs):
        for entry in logs:
            vals = [str(v).lower() for v in entry.values()]
            if any(v.startswith("warn") for v in vals) and "same" in str(entry):
                return True
        return False

    logs = s.wait_logs(has_warn)
    assert has_warn(logs), s.log_text()
    assert s.get("/same2").body == b"new"
    assert s.get("/same").status == 404


def _invalid_not_served(s, path):
    if not s.ready:
        return  # rejecting the whole config at startup is acceptable
    assert s.alive()
    r = s.get(path)
    assert r.status == 404
    assert r.body == b"not found"


def test_reject_multiple_reply_http(start_server):
    y = """
- key: two
  expect:
    http: {method: GET, path: /two}
  actions:
    - reply_http: {status_code: 200, body: one}
    - reply_http: {status_code: 201, body: two}
"""
    s = start_server({"t.yaml": y}, require_ready=False)
    _invalid_not_served(s, "/two")


def test_reject_missing_key(start_server):
    y = """
- kind: Behavior
  expect:
    http: {method: GET, path: /nokey}
  actions:
    - reply_http: {status_code: 200, body: x}
"""
    s = start_server({"t.yaml": y}, require_ready=False)
    _invalid_not_served(s, "/nokey")


def test_reject_empty_key(start_server):
    y = """
- key: ""
  expect:
    http: {method: GET, path: /emptykey}
  actions:
    - reply_http: {status_code: 200, body: x}
"""
    s = start_server({"t.yaml": y}, require_ready=False)
    _invalid_not_served(s, "/emptykey")


def test_request_response_logged_as_json(start_server):
    s = start_server({"p.yaml": PING})
    assert s.get("/ping").status == 200
    needed = {"http_path", "http_method", "http_host", "http_req", "http_res"}

    def found(logs):
        return any(needed <= set(e) and e.get("http_path") == "/ping" for e in logs)

    logs = s.wait_logs(found)
    assert found(logs), s.log_text()
    entry = next(e for e in logs if needed <= set(e) and e.get("http_path") == "/ping")
    assert entry["http_method"] == "GET"


def test_log_level_error_suppresses_info_request_logs(start_server):
    s = start_server({"p.yaml": PING}, env={"HM_LOG_LEVEL": "error"})
    assert s.get("/ping").status == 200
    # a second request after the first ensures prior handling finished
    assert s.get("/ping").status == 200
    time.sleep(0.3)
    logs = s.json_logs()
    assert not any("http_req" in e for e in logs), s.log_text()
