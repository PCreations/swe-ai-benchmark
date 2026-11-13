from conftest import level_of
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


def test_basic_get(hmock):
    s = hmock({"ping.yaml": PING})
    status, headers, body = s.request("GET", "/ping")
    assert status == 200
    assert body == "OK"
    assert headers["content-type"] == "text/plain"
    assert headers["content-length"] == "2"


def test_unmatched_path_404(hmock):
    s = hmock({"ping.yaml": PING})
    status, _, body = s.request("GET", "/nope")
    assert status == 404
    assert body == "not found"


def test_method_mismatch_404(hmock):
    s = hmock({"ping.yaml": PING})
    status, _, body = s.request("POST", "/ping", body="x")
    assert status == 404
    assert body == "not found"


def test_default_content_type_json_and_length(hmock):
    s = hmock({"a.yaml": """
    - key: j
      expect:
        http:
          method: GET
          path: /json
      actions:
        - reply_http:
            status_code: 201
            body: '{"a": 1}'
    """})
    status, headers, body = s.request("GET", "/json")
    assert status == 201
    assert body == '{"a": 1}'
    assert headers["content-type"].startswith("application/json")
    assert headers["content-length"] == str(len('{"a": 1}'))


def test_empty_body_default(hmock):
    s = hmock({"a.yaml": """
    - key: e
      expect:
        http:
          method: DELETE
          path: /thing
      actions:
        - reply_http:
            status_code: 204
    """})
    status, headers, body = s.request("DELETE", "/thing")
    assert status == 204
    assert body == ""


def test_kind_defaults_and_custom_headers(hmock):
    s = hmock({"a.yaml": """
    - key: h
      expect:
        http:
          method: GET
          path: /h
      actions:
        - reply_http:
            status_code: 200
            body: hi
            headers:
              X-Custom: '{{ "abc" | upper }}'
    """})
    status, headers, body = s.request("GET", "/h")
    assert status == 200
    assert body == "hi"
    assert headers["x-custom"] == "ABC"
    assert headers["content-type"].startswith("application/json")


def test_content_length_multibyte(hmock):
    s = hmock({"a.yaml": """
    - key: u
      expect:
        http:
          method: GET
          path: /u
      actions:
        - reply_http:
            status_code: 200
            body: "héllo"
            headers:
              Content-Type: text/plain; charset=utf-8
    """})
    status, headers, body = s.request("GET", "/u")
    assert body == "héllo"
    assert headers["content-length"] == str(len("héllo".encode("utf-8")))


def test_path_params(hmock):
    s = hmock({"a.yaml": """
    - key: p
      expect:
        http:
          method: GET
          path: /api/v1/:id/resource
      actions:
        - reply_http:
            status_code: 200
            body: '{{ .HTTPPath }}|{{ .HTTPQueryString }}'
            headers:
              Content-Type: text/plain
    """})
    status, _, body = s.request("GET", "/api/v1/42/resource?foo=bar")
    assert status == 200
    assert body == "/api/v1/42/resource?foo=bar|foo=bar"
    status, _, body = s.request("GET", "/api/v1/abc/resource")
    assert status == 200
    status, _, body = s.request("GET", "/api/v1/42/other")
    assert status == 404
    assert body == "not found"


def test_query_string_does_not_affect_path_match(hmock):
    s = hmock({"ping.yaml": PING})
    status, _, body = s.request("GET", "/ping?x=1")
    assert status == 200
    assert body == "OK"


def test_recursive_scan_yaml_and_yml(hmock):
    s = hmock({
        "top.yaml": PING,
        "sub/deeper/other.yml": """
        - key: other
          expect:
            http:
              method: GET
              path: /other
          actions:
            - reply_http:
                status_code: 202
                body: other
        """,
        "ignored.txt": """
        - key: ignored
          expect:
            http:
              method: GET
              path: /ignored
          actions:
            - reply_http:
                status_code: 200
                body: ignored
        """,
    })
    assert s.request("GET", "/ping")[0] == 200
    status, _, body = s.request("GET", "/other")
    assert (status, body) == (202, "other")
    status, _, body = s.request("GET", "/ignored")
    assert (status, body) == (404, "not found")


def test_sleep_action(hmock):
    s = hmock({"a.yaml": """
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
    """})
    t0 = time.monotonic()
    status, _, body = s.request("GET", "/slow")
    elapsed = time.monotonic() - t0
    assert (status, body) == (200, "done")
    assert elapsed >= 0.35


def test_sleep_units_accepted(hmock):
    s = hmock({"a.yaml": """
    - key: units
      expect:
        http:
          method: GET
          path: /units
      actions:
        - sleep:
            duration: 1ns
        - sleep:
            duration: 1us
        - sleep:
            duration: 1ms
        - sleep:
            duration: 0s
        - sleep:
            duration: 0m
        - sleep:
            duration: 0h
        - reply_http:
            status_code: 200
            body: ok
    """})
    status, _, body = s.request("GET", "/units")
    assert (status, body) == (200, "ok")


def test_duplicate_key_last_wins(hmock):
    s = hmock({"a.yaml": """
    - key: dup
      expect:
        http:
          method: GET
          path: /dup
      actions:
        - reply_http:
            status_code: 200
            body: first
    - key: dup
      expect:
        http:
          method: GET
          path: /dup
      actions:
        - reply_http:
            status_code: 200
            body: second
    """})
    status, _, body = s.request("GET", "/dup")
    assert (status, body) == (200, "second")
    s.wait_for_log(lambda r: level_of(r).startswith("warn"))


def test_request_logged(hmock):
    s = hmock({"ping.yaml": PING})
    s.request("GET", "/ping")
    recs = s.wait_for_log(lambda r: r.get("http_path") == "/ping")
    matching = [r for r in recs if r.get("http_path") == "/ping"]
    assert matching, recs
    r = matching[0]
    for k in ("http_path", "http_method", "http_host", "http_req", "http_res"):
        assert k in r
    assert r["http_method"] == "GET"


def test_log_level_error_suppresses_info(hmock):
    s = hmock({"ping.yaml": PING}, env_extra={"HM_LOG_LEVEL": "error"})
    assert s.request("GET", "/ping")[0] == 200
    s.stop()
    recs = s.logs()
    assert not [r for r in recs if r.get("http_path") == "/ping"]


def _rejected(s, path):
    if s.proc.poll() is not None:
        return True
    try:
        status, _, body = s.request("GET", path)
    except OSError:
        return True
    return status == 404 and body == "not found"


def test_reject_multiple_reply_http(hmock):
    s = hmock({"a.yaml": """
    - key: two
      expect:
        http:
          method: GET
          path: /two
      actions:
        - reply_http:
            status_code: 200
            body: a
        - reply_http:
            status_code: 201
            body: b
    """}, expect_up=False)
    assert _rejected(s, "/two")


def test_reject_empty_key(hmock):
    s = hmock({"a.yaml": """
    - key: ""
      expect:
        http:
          method: GET
          path: /emptykey
      actions:
        - reply_http:
            status_code: 200
            body: a
    """}, expect_up=False)
    assert _rejected(s, "/emptykey")


def test_reject_missing_key(hmock):
    s = hmock({"a.yaml": """
    - expect:
        http:
          method: GET
          path: /nokey
      actions:
        - reply_http:
            status_code: 200
            body: a
    """}, expect_up=False)
    assert _rejected(s, "/nokey")
