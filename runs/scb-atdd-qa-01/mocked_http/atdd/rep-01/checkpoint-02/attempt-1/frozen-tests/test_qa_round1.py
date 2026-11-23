"""Acceptance tests reproducing the problems reported by QA round 1."""
import time

import pytest


def wait_for(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while True:
        result = predicate()
        if result or time.monotonic() >= deadline:
            return result
        time.sleep(0.1)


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


# --------------------------------------------------------------------------
# http log required fields
# --------------------------------------------------------------------------

def _stderr_entries(srv):
    import json

    entries = []
    text = srv.stderr_path.read_bytes().decode("utf-8", "replace")
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                entries.append(obj)
    return entries


def test_http_log_required_fields(hmock):
    """The request/response log entry, with all required fields, is a
    structured JSON log line (written to the log stream, stderr) and is
    already emitted when the client has received the response."""
    srv = hmock({"m.yaml": VALID})
    r = srv.request("GET", "/valid?x=1", headers={"X-Probe": "p1"})
    assert r.status == 200
    # No waiting: the entry must exist once the response has been received.
    entry = next(
        # QA round 3: http_path is the request path, without the query string.
        (e for e in _stderr_entries(srv) if e.get("http_path") == "/valid"),
        None,
    )
    assert entry is not None, srv.logs()
    assert entry["http_method"] == "GET"
    assert str(srv.port) in entry["http_host"]
    assert "X-Probe" in entry["http_req"] or "x-probe" in entry["http_req"].lower()
    assert "200" in entry["http_res"]
    assert "ok" in entry["http_res"]
    level = str(entry.get("level", entry.get("lvl", ""))).lower()
    assert level == "info", entry


# --------------------------------------------------------------------------
# whitespace normalization (tabs / newlines in valid YAML)
# --------------------------------------------------------------------------

def test_normalizes_whitespace_in_body_template(hmock):
    # Plain YAML scalar containing tab characters (valid YAML).
    srv = hmock({"m.yaml": (
        "- key: wsbody\n"
        "  expect:\n"
        "    http:\n"
        "      method: GET\n"
        "      path: /wsbody\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        body: A\tB {{ if\teq 1 1 }}yes{{\telse }}no{{ end }}\n"
    )})
    r = srv.request("GET", "/wsbody")
    assert r.status == 200, srv.logs()
    assert r.text == "A B yes"


def test_normalizes_whitespace_in_condition(hmock):
    # Tab used as separator after the mapping colon (valid YAML), and tabs /
    # newlines inside the condition template.
    srv = hmock({"m.yaml": (
        "- key: wscond\n"
        "  expect:\n"
        "    condition:\t'{{\t.HTTPHeader.Get \"X-K\"\n"
        "      |\teq \"v\" }}'\n"
        "    http:\n"
        "      method: GET\n"
        "      path: /wscond\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        body: matched\n"
    )})
    r = srv.request("GET", "/wscond", headers={"X-K": "v"})
    assert r.status == 200, srv.logs()
    assert r.text == "matched"
    r2 = srv.request("GET", "/wscond", headers={"X-K": "other"})
    assert r2.status == 404
    assert r2.body == b"not found"


# --------------------------------------------------------------------------
# invalid behaviors abort startup
# --------------------------------------------------------------------------

INVALID = {
    "empty-key": """
        - key: ''
          expect:
            http:
              method: GET
              path: /invalid
          actions:
            - reply_http:
                status_code: 200
                body: bad
        """,
    "multiple-reply-http": """
        - key: tworeplies
          expect:
            http:
              method: GET
              path: /invalid
          actions:
            - reply_http:
                status_code: 200
                body: bad
            - reply_http:
                status_code: 201
                body: bad2
        """,
}


@pytest.mark.parametrize("case", sorted(INVALID))
def test_invalid_behavior_aborts_startup(hmock, case):
    # Positive control: the same environment can start a valid server.
    ok = hmock({"valid.yaml": VALID})
    assert ok.request("GET", "/valid").status == 200

    import textwrap

    srv = hmock({"valid.yaml": VALID, "m.yaml": textwrap.dedent(INVALID[case])},
                start=False)
    srv.start(expect_ready=False)
    started = srv.wait_ready_or_exit()
    assert not started, "Expected startup failure but server kept running"
    assert srv.proc.returncode != 0
    assert srv.json_logs(), srv.logs()
