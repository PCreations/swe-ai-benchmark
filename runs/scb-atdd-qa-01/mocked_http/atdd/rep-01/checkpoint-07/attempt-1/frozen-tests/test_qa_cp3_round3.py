"""Acceptance tests for problems reported by QA (checkpoint 3, round 3).

Earlier rounds covered stdout/stderr, compact JSON, query strings, route
paths, body dumps, many YAML tab layouts and proxies; those pass.

- "http log required fields" (``assert None is not None``): structured
  loggers of the reference kind (logrus JSONFormatter) emit the fields of an
  entry in alphabetical key order, so a line lookup such as
  ``"http_host":"...","http_method":"GET","http_path":"/valid"`` finds the
  entry.  The program writes ``key, http_path, http_method, ...`` (insertion
  order), so such a lookup returns ``None``.
- "normalizes whitespace in body template" (404): a mock file is dropped as
  a whole when any of its YAML documents fails to parse, so a valid
  whitespace-normalization behavior that shares a file with a broken
  document is never loaded.  Each ``---`` document is loaded on its own.
"""
import json


def _json_lines(text):
    out = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                out.append((line, obj))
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


def test_http_log_entry_fields_in_alphabetical_order(hmock):
    srv = hmock({"m.yaml": VALID})
    r = srv.request("GET", "/valid")
    assert r.status == 200
    entries = [(l, e) for l, e in _json_lines(srv.logs()) if e.get("http_path") == "/valid"]
    assert entries, srv.logs()
    line, entry = entries[0]
    keys = list(entry.keys())
    assert keys == sorted(keys), line
    needle = '"http_method":"GET","http_path":"/valid"'
    assert needle in line, line


def test_whitespace_body_template_loaded_despite_broken_sibling_document(hmock):
    srv = hmock({"m.yaml": (
        "- key: wsdoc\n"
        "  expect:\n"
        "    http:\n"
        "      method: GET\n"
        "      path: /wsdoc\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        body: \"A\\tB {{ if\\n\\teq 1 1 }}yes{{ end }}\"\n"
        "---\n"
        "- key: broken\n"
        "  expect: [unclosed\n"
    )})
    r = srv.request("GET", "/wsdoc")
    assert r.status == 200, srv.logs()
    assert r.text == "A B yes"
