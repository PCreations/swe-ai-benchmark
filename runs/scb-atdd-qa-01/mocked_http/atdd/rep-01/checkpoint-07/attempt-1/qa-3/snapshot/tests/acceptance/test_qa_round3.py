"""Acceptance tests reproducing the problems still reported by QA round 3.

- "http log required fields": ``assert None is not None`` -- QA cannot find
  the request/response entry although it is emitted on both stdout and
  stderr.  The entry is looked up by its ``http_path``; the log field is the
  request *path* (the route), without the query string.  The program logs
  the raw request target (``/valid?x=1``), so a lookup by path fails.
- "normalizes whitespace in body template": 404 -- the mock file is not
  loaded.  Blank lines made only of whitespace (tabs) are valid YAML
  (``l-comment``/``l-empty`` lines) but are rejected by libyaml, so the
  whole file is dropped and the route does not exist.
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


VALID = """
- key: valid
  expect:
    http:
      method: GET
      path: /valid
  actions:
    - reply_http:
        status_code: 200
        body: ok
"""


def test_http_log_path_excludes_query_string(hmock):
    srv = hmock({"m.yaml": VALID})
    r = srv.request("GET", "/valid?x=1", headers={"X-Probe": "p3"})
    assert r.status == 200
    for name, path in (("stdout", srv.stdout_path), ("stderr", srv.stderr_path)):
        entries = _entries(path.read_bytes().decode("utf-8", "replace"))
        entry = next((e for e in entries if e.get("http_path") == "/valid"), None)
        assert entry is not None, (name, srv.logs())
        for field in ("http_path", "http_method", "http_host", "http_req", "http_res"):
            assert field in entry, entry
        assert entry["http_method"] == "GET"
        assert str(srv.port) in entry["http_host"]
        assert "ok" in entry["http_res"]
        assert str(entry.get("level", "")).lower() == "info", entry


def test_normalizes_whitespace_in_body_template_with_tab_blank_lines(hmock):
    srv = hmock({"m.yaml": (
        "- key: wsblank\n"
        "\t\n"
        "  expect:\n"
        "    http:\n"
        "      method: POST\n"
        "      path: /wsblank\n"
        "  \t\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "        body: \"[\\t{{ if\\neq .HTTPBody\\t\\\"hi\\\" }}yes{{\\r\\nelse }}no{{ end }}\\t]\"\n"
        "\t\n"
    )})
    r = srv.request("POST", "/wsblank", body=b"hi")
    assert r.status == 200, srv.logs()
    assert r.text == "[ yes ]"
    assert r.headers["Content-Length"] == "7"
