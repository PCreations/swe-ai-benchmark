"""Acceptance tests for checkpoint 2: richer template helpers,
file-backed response bodies (``body_from_file``) and templated headers."""
import hashlib
import hmac
import html
import json
import uuid

import pytest


def _q(s):
    """YAML single-quoted scalar."""
    return "'" + s.replace("'", "''") + "'"


def _behavior(key, path, body_tpl, method="POST", extra=""):
    return (
        "- key: %s\n"
        "  expect:\n"
        "    http:\n"
        "      method: %s\n"
        "      path: %s\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "        body: %s\n%s" % (key, method, path, _q(body_tpl), extra)
    )


def _run_cases(hmock, cases):
    """cases: list of (template, request_body_bytes, expected_text)."""
    entries = [_behavior("c%d" % i, "/c/%d" % i, tpl) for i, (tpl, _, _) in enumerate(cases)]
    srv = hmock({"cases.yaml": "".join(entries)})
    failures = []
    for i, (tpl, data, expected) in enumerate(cases):
        r = srv.request("POST", "/c/%d" % i, body=data)
        got = r.body.decode("utf-8", "replace")
        if r.status != 200 or got != expected:
            failures.append({"tpl": tpl, "data": data, "expected": expected,
                             "status": r.status, "got": got})
    assert not failures, failures


# --------------------------------------------------------------------------
# jsonPath
# --------------------------------------------------------------------------

JSON_DOC = b'{"foo": "fooval", "nested": {"bar": "barval"}}'


def test_json_path(hmock):
    _run_cases(hmock, [
        ('{{ jsonPath "foo" .HTTPBody }}', JSON_DOC, "fooval"),
        ('{{ jsonPath "//bar" .HTTPBody }}', JSON_DOC, "barval"),
        ('{{ jsonPath "nested/bar" .HTTPBody }}', JSON_DOC, "barval"),
        ('[{{ jsonPath "missing" .HTTPBody }}]', JSON_DOC, "[]"),
        ('[{{ jsonPath "//nothere" .HTTPBody }}]', JSON_DOC, "[]"),
        ('[{{ jsonPath "foo" .HTTPBody }}]', b"", "[]"),
        ('[{{ jsonPath "foo" "" }}]', b"", "[]"),
    ])


# --------------------------------------------------------------------------
# gJsonPath
# --------------------------------------------------------------------------

GJSON_DOC = json.dumps({
    "context": {"type": "order"},
    "user": {"address": {"city": "Paris"}},
    "items": [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}, {"id": 3, "name": "c"}],
    "users": [{"name": "alice"}, {"name": "bob"}],
    "count": 42,
    "flag": True,
}).encode()


def test_gjson_path(hmock):
    _run_cases(hmock, [
        ('{{ gJsonPath "context.type" .HTTPBody }}', GJSON_DOC, "order"),
        ('{{ gJsonPath "user.address.city" .HTTPBody }}', GJSON_DOC, "Paris"),
        ('{{ gJsonPath "users.1.name" .HTTPBody }}', GJSON_DOC, "bob"),
        ('{{ gJsonPath "items.0.name" .HTTPBody }}', GJSON_DOC, "a"),
        ('{{ gJsonPath "items.#" .HTTPBody }}', GJSON_DOC, "3"),
        ('{{ gJsonPath "count" .HTTPBody }}', GJSON_DOC, "42"),
        ('{{ gJsonPath "flag" .HTTPBody }}', GJSON_DOC, "true"),
        ('[{{ gJsonPath "user.address.zip" .HTTPBody }}]', GJSON_DOC, "[]"),
        ('[{{ gJsonPath "nope" .HTTPBody }}]', GJSON_DOC, "[]"),
        ('[{{ gJsonPath "users.9.name" .HTTPBody }}]', GJSON_DOC, "[]"),
        ('[{{ gJsonPath "context.type" .HTTPBody }}]', b"", "[]"),
    ])


def test_gjson_path_array_wildcard(hmock):
    srv = hmock({"m.yaml": _behavior("w", "/w", '{{ gJsonPath "items.#.id" .HTTPBody }}')})
    r = srv.request("POST", "/w", body=GJSON_DOC)
    assert r.status == 200
    assert json.loads(r.text) == [1, 2, 3]
    assert r.text.replace(" ", "") == "[1,2,3]"


def test_gjson_path_items_index_whole_element(hmock):
    srv = hmock({"m.yaml": _behavior("w", "/w", '{{ gJsonPath "items.1" .HTTPBody }}')})
    r = srv.request("POST", "/w", body=GJSON_DOC)
    assert r.status == 200
    assert json.loads(r.text) == {"id": 2, "name": "b"}


def test_gjson_path_invalid_json_is_render_error(hmock):
    srv = hmock({"m.yaml": _behavior("bad", "/bad", 'OK:{{ gJsonPath "a" .HTTPBody }}')})
    r = srv.request("POST", "/bad", body=b"{not json")
    assert not (r.status == 200 and r.text.startswith("OK:")), (r.status, r.text)
    assert r.status != 200
    # A valid request to the same behavior still works.
    r = srv.request("POST", "/bad", body=b'{"a": "x"}')
    assert r.status == 200
    assert r.text == "OK:x"


# --------------------------------------------------------------------------
# xmlPath
# --------------------------------------------------------------------------

XML_DOC = b"<root><a>hello</a><b><c>deep</c></b></root>"


def test_xml_path(hmock):
    _run_cases(hmock, [
        ('{{ xmlPath "/root/a" .HTTPBody }}', XML_DOC, "hello"),
        ('{{ xmlPath "//c" .HTTPBody }}', XML_DOC, "deep"),
        ('{{ xmlPath "/root/b/c" .HTTPBody }}', XML_DOC, "deep"),
        ('[{{ xmlPath "/root/zzz" .HTTPBody }}]', XML_DOC, "[]"),
        ('[{{ xmlPath "//nothing" .HTTPBody }}]', XML_DOC, "[]"),
        ('[{{ xmlPath "/root/a" .HTTPBody }}]', b"", "[]"),
    ])


# --------------------------------------------------------------------------
# uuidv5
# --------------------------------------------------------------------------

def test_uuidv5_is_deterministic_oid_namespace(hmock):
    expected_hello = str(uuid.uuid5(uuid.NAMESPACE_OID, "hello"))
    expected_body = str(uuid.uuid5(uuid.NAMESPACE_OID, "some-id-123"))
    _run_cases(hmock, [
        ('{{ uuidv5 "hello" }}', b"", expected_hello),
        ('{{ uuidv5 .HTTPBody }}', b"some-id-123", expected_body),
        ('{{ uuidv5 "hello" }}|{{ uuidv5 "hello" }}', b"", expected_hello + "|" + expected_hello),
    ])


def test_uuidv5_same_across_restarts(hmock):
    files = {"m.yaml": _behavior("u", "/u", '{{ uuidv5 .HTTPBody }}')}
    a = hmock(files)
    first = a.request("POST", "/u", body=b"abc")
    second = a.request("POST", "/u", body=b"abc")
    a.stop()
    b = hmock(files)
    third = b.request("POST", "/u", body=b"abc")
    assert first.status == second.status == third.status == 200
    assert first.text == second.text == third.text == str(uuid.uuid5(uuid.NAMESPACE_OID, "abc"))


# --------------------------------------------------------------------------
# regex helpers
# --------------------------------------------------------------------------

def test_regex_submatch_helpers(hmock):
    _run_cases(hmock, [
        ('{{ index (regexFindAllSubmatch "([a-z]+)-([0-9]+)" "xx abc-123 def-456") 0 }}', b"", "abc-123"),
        ('{{ index (regexFindAllSubmatch "([a-z]+)-([0-9]+)" "xx abc-123 def-456") 1 }}', b"", "abc"),
        ('{{ index (regexFindAllSubmatch "([a-z]+)-([0-9]+)" "xx abc-123 def-456") 2 }}', b"", "123"),
        ('{{ len (regexFindAllSubmatch "([a-z]+)-([0-9]+)" "xx abc-123 def-456") }}', b"", "3"),
        ('{{ range $i, $v := regexFindAllSubmatch "(a)(b)" "zab" }}{{ $i }}={{ $v }};{{ end }}', b"", "0=ab;1=a;2=b;"),
        ('{{ len (regexFindAllSubmatch "q(x)" "abc") }}', b"", "0"),
        ('{{ regexFindFirstSubmatch "id=([0-9]+)" "a id=77 id=88" }}', b"", "77"),
        ('{{ regexFindFirstSubmatch "id=([0-9]+)" .HTTPBody }}', b"user id=5", "5"),
        ('[{{ regexFindFirstSubmatch "id=([0-9]+)" "nothing" }}]', b"", "[]"),
        ('[{{ regexFindFirstSubmatch "id=[0-9]+" "id=1" }}]', b"", "[]"),
    ])


# --------------------------------------------------------------------------
# hmacSHA256, isLastIndex, htmlEscapeString
# --------------------------------------------------------------------------

def test_hmac_sha256(hmock):
    exp1 = hmac.new(b"secret", b"payload", hashlib.sha256).hexdigest()
    exp2 = hmac.new(b"k", b'{"a":1}', hashlib.sha256).hexdigest()
    _run_cases(hmock, [
        ('{{ hmacSHA256 "secret" "payload" }}', b"", exp1),
        ('{{ hmacSHA256 "k" .HTTPBody }}', b'{"a":1}', exp2),
    ])


def test_is_last_index(hmock):
    _run_cases(hmock, [
        ('{{ isLastIndex 2 (splitList "," "a,b,c") }}', b"", "true"),
        ('{{ isLastIndex 1 (splitList "," "a,b,c") }}', b"", "false"),
        ('{{ isLastIndex 0 (splitList "," "a") }}', b"", "true"),
        ('{{ $l := splitList "," "a,b,c" }}{{ range $i, $v := $l }}{{ $v }}{{ if not (isLastIndex $i $l) }},{{ end }}{{ end }}',
         b"", "a,b,c"),
    ])


def test_html_escape_string(hmock):
    srv = hmock({"m.yaml": _behavior("e", "/e", '{{ htmlEscapeString .HTTPBody }}')})
    raw = "<a href=\"x\">Tom & Jerry's</a>"
    r = srv.request("POST", "/e", body=raw.encode())
    assert r.status == 200
    out = r.text
    for ch in "<>\"'":
        assert ch not in out, out
    assert "&lt;a" in out and "&lt;/a&gt;" in out
    assert "&amp;" in out
    assert html.unescape(out) == raw


# --------------------------------------------------------------------------
# body_from_file
# --------------------------------------------------------------------------

def _file_behavior(key, path, body_from_file, body=None, headers=None):
    lines = [
        "- key: %s" % key,
        "  expect:",
        "    http:",
        "      method: POST",
        "      path: %s" % path,
        "  actions:",
        "    - reply_http:",
        "        status_code: 200",
        "        body_from_file: %s" % _q(body_from_file),
    ]
    if body is not None:
        lines.append("        body: %s" % _q(body))
    if headers:
        lines.append("        headers:")
        for k, v in headers.items():
            lines.append("          %s: %s" % (k, _q(v)))
    return "\n".join(lines) + "\n"


def test_body_from_file_static(hmock):
    srv = hmock({
        "m.yaml": _file_behavior("f", "/f", "static.json"),
        "static.json": '{"hello": "world"}',
    })
    r = srv.request("POST", "/f")
    assert r.status == 200, srv.logs()
    assert json.loads(r.text) == {"hello": "world"}
    assert r.headers["Content-Length"] == str(len(r.body))


def test_body_from_file_relative_to_templates_dir_subdirectory(hmock):
    srv = hmock({
        "mocks/m.yaml": _file_behavior("f", "/f", "files/resp.txt"),
        "files/resp.txt": "from-subdir",
    })
    r = srv.request("POST", "/f")
    assert r.status == 200, srv.logs()
    assert r.text == "from-subdir"


def test_body_from_file_is_rendered_with_request_context(hmock):
    srv = hmock({
        "m.yaml": _file_behavior("f", "/users/:id", "user.tpl"),
        "user.tpl": ('{"id": "{{ .HTTPPathParams.id }}", '
                     '"type": "{{ gJsonPath "context.type" .HTTPBody }}", '
                     '"hdr": "{{ .HTTPHeader.Get "X-Req" }}", '
                     '"up": "{{ upper "abc" }}"}'),
    })
    r = srv.request("POST", "/users/42", headers={"X-Req": "rq"},
                    body=b'{"context": {"type": "order"}}')
    assert r.status == 200, srv.logs()
    assert json.loads(r.text) == {"id": "42", "type": "order", "hdr": "rq", "up": "ABC"}


def test_body_from_file_rendered_per_request(hmock):
    srv = hmock({
        "m.yaml": _file_behavior("f", "/echo", "echo.tpl"),
        "echo.tpl": "got:{{ .HTTPBody }}",
    })
    assert srv.request("POST", "/echo", body=b"one").text == "got:one"
    assert srv.request("POST", "/echo", body=b"two").text == "got:two"


def test_body_takes_precedence_over_body_from_file(hmock):
    srv = hmock({
        "m.yaml": _file_behavior("f", "/f", "file.txt", body="inline-body"),
        "file.txt": "file-body",
    })
    r = srv.request("POST", "/f")
    assert r.status == 200, srv.logs()
    assert r.text == "inline-body"


def test_body_from_file_used_when_body_empty(hmock):
    srv = hmock({
        "m.yaml": _file_behavior("f", "/f", "file.txt", body=""),
        "file.txt": "file-body",
    })
    r = srv.request("POST", "/f")
    assert r.status == 200, srv.logs()
    assert r.text == "file-body"


def test_body_from_file_snapshot_is_stable_after_file_change(hmock):
    srv = hmock({
        "m.yaml": _file_behavior("f", "/f", "file.txt"),
        "file.txt": "original",
    # Checkpoint 6: with hot reload (default on) edits under the templates
    # directory become visible; the snapshot is stable per loaded config.
    }, env={"HM_TEMPLATES_DIR_HOT_RELOAD": "false"})
    r = srv.request("POST", "/f")
    assert r.status == 200, srv.logs()
    assert r.text == "original"
    (srv.templates / "file.txt").write_text("modified")
    r = srv.request("POST", "/f")
    assert r.status == 200
    assert r.text == "original"


def test_body_from_file_with_template_functions_and_header(hmock):
    srv = hmock({
        "m.yaml": _file_behavior("f", "/f", "sig.tpl",
                                 headers={"X-Sig": '{{ hmacSHA256 "s" .HTTPBody }}'}),
        "sig.tpl": '{{ uuidv5 .HTTPBody }}',
    })
    r = srv.request("POST", "/f", body=b"data")
    assert r.status == 200, srv.logs()
    assert r.text == str(uuid.uuid5(uuid.NAMESPACE_OID, "data"))
    assert r.headers["X-Sig"] == hmac.new(b"s", b"data", hashlib.sha256).hexdigest()


# --------------------------------------------------------------------------
# Templated headers
# --------------------------------------------------------------------------

def test_header_values_are_templates(hmock):
    extra_headers = (
        "          X-Echo: '{{ .HTTPHeader.Get \"X-In\" }}'\n"
        "          X-Param: 'p-{{ .HTTPPathParams.id }}'\n"
        "          X-Json: '{{ gJsonPath \"a.b\" .HTTPBody }}'\n"
        "          X-Uuid: '{{ uuidv5 \"k\" }}'\n"
        "          X-Static: plain\n"
    )
    yaml_text = (
        "- key: h\n"
        "  expect:\n"
        "    http:\n"
        "      method: POST\n"
        "      path: /h/:id\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        body: ok\n"
        "        headers:\n" + extra_headers
    )
    srv = hmock({"m.yaml": yaml_text})
    r = srv.request("POST", "/h/9", headers={"X-In": "inval"}, body=b'{"a": {"b": "deep"}}')
    assert r.status == 200, srv.logs()
    assert r.text == "ok"
    assert r.headers["X-Echo"] == "inval"
    assert r.headers["X-Param"] == "p-9"
    assert r.headers["X-Json"] == "deep"
    assert r.headers["X-Uuid"] == str(uuid.uuid5(uuid.NAMESPACE_OID, "k"))
    assert r.headers["X-Static"] == "plain"
