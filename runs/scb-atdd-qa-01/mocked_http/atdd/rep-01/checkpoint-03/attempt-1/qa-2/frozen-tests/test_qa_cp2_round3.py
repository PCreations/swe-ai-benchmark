"""Acceptance tests reproducing problems reported by QA (checkpoint 2, round 3).

Both scenarios are checkpoint-1 regressions that earlier rounds did not pin
down (query string, stdout/stderr, body dumps and several YAML tab layouts
are already covered and pass).

- "http log required fields" (``assert None is not None``): the
  request/response entry's ``http_path`` is the *matched route* of the
  behavior (``/users/:id``), like the routing layer reports it, not the
  concrete request path (``/users/42``).  A lookup by route finds nothing.
- "normalizes whitespace in body template" (404): templates spread over
  several lines are normalized (newlines/tabs become spaces), so a
  multi-line ``{{ if }}`` condition guarding a templated body renders
  ``" true "``.  Surrounding whitespace is not significant; the behavior
  must match instead of answering 404.
"""
import json


def _entries(text):
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


USERS = """
- key: user
  expect:
    http:
      method: GET
      path: /users/:id
  actions:
    - reply_http:
        status_code: 200
        headers:
          Content-Type: text/plain
        body: 'user-{{ .HTTPPathParams.id }}'
"""


def test_http_log_path_is_matched_route(hmock):
    srv = hmock({"m.yaml": USERS})
    r = srv.request("GET", "/users/42")
    assert r.status == 200 and r.text == "user-42"
    text = (srv.stdout_path.read_bytes() + b"\n" + srv.stderr_path.read_bytes()).decode("utf-8", "replace")
    entries = _entries(text)
    entry = next((e for e in entries if e.get("http_path") == "/users/:id"), None)
    assert entry is not None, entries
    assert entry["http_method"] == "GET"
    assert entry["http_res"] == "user-42"
    assert str(srv.port) in entry["http_host"]


WS = (
    "- key: wsmulti\n"
    "  expect:\n"
    "    condition: |\n"
    "      {{ if eq .HTTPBody \"go\" }}\n"
    "        true\n"
    "      {{ end }}\n"
    "    http:\n"
    "      method: POST\n"
    "      path: /wsmulti\n"
    "  actions:\n"
    "    - reply_http:\n"
    "        status_code: 200\n"
    "        headers:\n"
    "          Content-Type: text/plain\n"
    "        body: |\n"
    "          {{ if eq .HTTPBody \"go\" }}\n"
    "          \tgo-ok\n"
    "          {{ end }}\n"
)


def test_normalizes_whitespace_multiline_condition_and_body_template(hmock):
    srv = hmock({"m.yaml": WS})
    r = srv.request("POST", "/wsmulti", body=b"go")
    assert r.status == 200, srv.logs()
    assert r.text.split() == ["go-ok"]
    r2 = srv.request("POST", "/wsmulti", body=b"stop")
    assert r2.status == 404
