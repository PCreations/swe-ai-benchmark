"""Acceptance tests: richer template helpers, body_from_file, templated headers."""
import hashlib
import hmac
import json
import uuid

import pytest


def _mock(key, path, body, method="GET", headers=None, condition=None, extra=None):
    reply = {"status_code": 200, "headers": headers or {"Content-Type": "text/plain"}}
    if body is not None:
        reply["body"] = body
    if extra:
        reply.update(extra)
    expect = {"http": {"method": method, "path": path}}
    if condition is not None:
        expect["condition"] = condition
    return {"key": key, "expect": expect, "actions": [{"reply_http": reply}]}


JSON_DOC = json.dumps({
    "foo": "bar",
    "context": {"type": "order"},
    "user": {"address": {"city": "Paris"}},
    "deep": {"inner": {"bar": "found-deep"}},
    "items": [{"id": "i1"}, {"id": "i2"}, {"id": "i3"}],
    "users": [{"name": "ann"}, {"name": "bob"}],
})

XML_DOC = "<root><a><b>hello</b></a><c id=\"x\">world</c></root>"

# (template, request body, expected response body)
CASES = [
    # jsonPath (XPath-style over JSON)
    ('{{ jsonPath "foo" .HTTPBody }}', JSON_DOC, "bar"),
    ('{{ jsonPath "//bar" .HTTPBody }}', JSON_DOC, "found-deep"),
    ('{{ jsonPath "context/type" .HTTPBody }}', JSON_DOC, "order"),
    ('[{{ jsonPath "nothing" .HTTPBody }}]', JSON_DOC, "[]"),
    ('[{{ jsonPath "foo" .HTTPBody }}]', "", "[]"),
    # gJsonPath (dot notation)
    ('{{ gJsonPath "foo" .HTTPBody }}', JSON_DOC, "bar"),
    ('{{ gJsonPath "context.type" .HTTPBody }}', JSON_DOC, "order"),
    ('{{ gJsonPath "user.address.city" .HTTPBody }}', JSON_DOC, "Paris"),
    ('{{ gJsonPath "items.0.id" .HTTPBody }}', JSON_DOC, "i1"),
    ('{{ gJsonPath "users.1.name" .HTTPBody }}', JSON_DOC, "bob"),
    ('{{ gJsonPath "items.#" .HTTPBody }}', JSON_DOC, "3"),
    ('[{{ gJsonPath "missing.field" .HTTPBody }}]', JSON_DOC, "[]"),
    ('[{{ gJsonPath "foo" .HTTPBody }}]', "", "[]"),
    # xmlPath
    ('{{ xmlPath "/root/a/b" .HTTPBody }}', XML_DOC, "hello"),
    ('{{ xmlPath "//c" .HTTPBody }}', XML_DOC, "world"),
    ('{{ xmlPath "//c[@id=\'x\']" .HTTPBody }}', XML_DOC, "world"),
    ('[{{ xmlPath "//nothing" .HTTPBody }}]', XML_DOC, "[]"),
    ('[{{ xmlPath "//b" .HTTPBody }}]', "", "[]"),
    # uuidv5
    ('{{ uuidv5 "hello" }}', "", str(uuid.uuid5(uuid.NAMESPACE_OID, "hello"))),
    ('{{ uuidv5 .HTTPBody }}', "some-input", str(uuid.uuid5(uuid.NAMESPACE_OID, "some-input"))),
    ('{{ eq (uuidv5 "a") (uuidv5 "a") }}', "", "true"),
    # regexFindAllSubmatch
    ('{{ index (regexFindAllSubmatch "(\\\\w+)@(\\\\w+)" "x bob@host y al@zz") 0 }}', "", "bob@host"),
    ('{{ index (regexFindAllSubmatch "(\\\\w+)@(\\\\w+)" "x bob@host y al@zz") 1 }}', "", "bob"),
    ('{{ index (regexFindAllSubmatch "(\\\\w+)@(\\\\w+)" "x bob@host y al@zz") 2 }}', "", "host"),
    ('{{ len (regexFindAllSubmatch "(\\\\w+)@(\\\\w+)" "x bob@host y al@zz") }}', "", "3"),
    ('{{ join "|" (regexFindAllSubmatch "id=(\\\\d+)" .HTTPBody) }}', "a id=42 b id=7", "id=42|42"),
    # regexFindFirstSubmatch
    ('{{ regexFindFirstSubmatch "id=(\\\\d+)" .HTTPBody }}', "a id=42 b id=7", "42"),
    ('[{{ regexFindFirstSubmatch "id=(\\\\d+)" .HTTPBody }}]', "nothing here", "[]"),
    ('[{{ regexFindFirstSubmatch "id=\\\\d+" .HTTPBody }}]', "a id=42", "[]"),
    # hmacSHA256
    ('{{ hmacSHA256 "secret" "message" }}', "",
     hmac.new(b"secret", b"message", hashlib.sha256).hexdigest()),
    ('{{ hmacSHA256 "k" .HTTPBody }}', "payload",
     hmac.new(b"k", b"payload", hashlib.sha256).hexdigest()),
    # isLastIndex
    ('{{ $l := splitList "," "a,b,c" }}{{ range $i, $v := $l }}{{ $v }}'
     '{{ if not (isLastIndex $i $l) }},{{ end }}{{ end }}', "", "a,b,c"),
    ('{{ $l := splitList "," "a,b,c" }}{{ isLastIndex 2 $l }}{{ isLastIndex 1 $l }}{{ isLastIndex 0 $l }}',
     "", "truefalsefalse"),
    # htmlEscapeString (quotes checked separately)
    ('{{ htmlEscapeString "<b>a & b</b>" }}', "", "&lt;b&gt;a &amp; b&lt;/b&gt;"),
]


def test_new_template_helpers(hmock):
    entries = [_mock(f"h{i}", f"/h/{i}", tpl, method="POST") for i, (tpl, _, _) in enumerate(CASES)]
    s = hmock({"helpers.yaml": json.dumps(entries)})
    failures = []
    for i, (tpl, req_body, expected) in enumerate(CASES):
        status, _, body = s.request("POST", f"/h/{i}", body=req_body)
        if (status, body) != (200, expected):
            failures.append((tpl, req_body, expected, status, body))
    assert not failures, failures


def test_gjsonpath_wildcard_returns_all_values(hmock):
    s = hmock({"a.yaml": json.dumps([
        _mock("w", "/w", '{{ gJsonPath "items.#.id" .HTTPBody }}', method="POST"),
    ])})
    status, _, body = s.request("POST", "/w", body=JSON_DOC)
    assert status == 200
    assert json.loads(body) == ["i1", "i2", "i3"]


def test_gjsonpath_returns_object_value(hmock):
    s = hmock({"a.yaml": json.dumps([
        _mock("o", "/o", '{{ gJsonPath "user.address" .HTTPBody }}', method="POST"),
    ])})
    status, _, body = s.request("POST", "/o", body=JSON_DOC)
    assert status == 200
    assert json.loads(body) == {"city": "Paris"}


def test_gjsonpath_invalid_json_is_render_error(hmock):
    # A render error in a condition skips the behavior.
    s = hmock({"a.yaml": json.dumps([
        _mock("g", "/g", "gjson-ok", method="POST",
              condition='{{ eq (gJsonPath "a" .HTTPBody) "" }}'),
        _mock("fallback", "/g", "fallback", method="POST"),
    ])})
    assert s.request("POST", "/g", body='{"b": 1}')[::2] == (200, "gjson-ok")
    assert s.request("POST", "/g", body='{"a": 1}')[::2] == (200, "fallback")
    assert s.request("POST", "/g", body="this is {not json")[::2] == (200, "fallback")


def test_helpers_in_conditions(hmock):
    s = hmock({"a.yaml": json.dumps([
        _mock("order", "/route", "order-route", method="POST",
              condition='{{ eq (gJsonPath "context.type" .HTTPBody) "order" }}'),
        _mock("xml", "/route", "xml-route", method="POST",
              condition='{{ eq (xmlPath "//kind" .HTTPBody) "x" }}'),
        _mock("other", "/route", "other-route", method="POST"),
    ])})
    assert s.request("POST", "/route", body='{"context": {"type": "order"}}')[::2] == (200, "order-route")
    assert s.request("POST", "/route", body="<m><kind>x</kind></m>")[::2] == (200, "xml-route")
    assert s.request("POST", "/route", body='{"context": {"type": "z"}}')[::2] == (200, "other-route")


def test_html_escape_string_quotes(hmock):
    s = hmock({"a.yaml": json.dumps([
        _mock("q", "/q", '{{ htmlEscapeString .HTTPBody }}', method="POST"),
    ])})
    status, _, body = s.request("POST", "/q", body="<a href=\"x\">it's & more</a>")
    assert status == 200
    assert '"' not in body and "'" not in body and "<" not in body and ">" not in body
    norm = (body.replace("&#34;", '"').replace("&quot;", '"')
            .replace("&#39;", "'").replace("&apos;", "'").replace("&#x27;", "'"))
    assert norm == "&lt;a href=\"x\"&gt;it's &amp; more&lt;/a&gt;"


# ---------------------------------------------------------------------------
# body_from_file
# ---------------------------------------------------------------------------

def test_body_from_file_static(hmock):
    s = hmock({
        "a.yaml": json.dumps([_mock("f", "/file", None, extra={"body_from_file": "bodies/static.txt"})]),
        "bodies/static.txt": "static file content",
    })
    status, headers, body = s.request("GET", "/file")
    assert (status, body) == (200, "static file content")
    assert headers["content-length"] == str(len("static file content"))


def test_body_from_file_is_template_with_request_context(hmock):
    tpl = ('{"name": "{{ gJsonPath "user.name" .HTTPBody }}", '
           '"hdr": "{{ .HTTPHeader.Get "X-Id" }}", '
           '"param": "{{ .HTTPPathParams.id }}", '
           '"q": "{{ .HTTPQueryString }}", '
           '"up": "{{ upper "abc" }}"}')
    s = hmock({
        "a.yaml": json.dumps([_mock("f", "/users/:id", None, method="POST",
                                    headers={"Content-Type": "application/json"},
                                    extra={"body_from_file": "resp.json"})]),
        "resp.json": tpl,
    })
    status, _, body = s.request("POST", "/users/77?x=1", headers={"X-Id": "hid"},
                                body='{"user": {"name": "ann"}}')
    assert status == 200
    assert json.loads(body) == {"name": "ann", "hdr": "hid", "param": "77", "q": "x=1", "up": "ABC"}
    # rendered per request
    status, _, body = s.request("POST", "/users/8", headers={"X-Id": "other"},
                                body='{"user": {"name": "bob"}}')
    assert json.loads(body) == {"name": "bob", "hdr": "other", "param": "8", "q": "", "up": "ABC"}


def test_body_takes_precedence_over_body_from_file(hmock):
    s = hmock({
        "a.yaml": json.dumps([
            _mock("both", "/both", "inline", extra={"body_from_file": "f.txt"}),
            _mock("empty", "/empty", "", extra={"body_from_file": "f.txt"}),
        ]),
        "f.txt": "from-file",
    })
    assert s.request("GET", "/both")[::2] == (200, "inline")
    assert s.request("GET", "/empty")[::2] == (200, "from-file")


def test_body_from_file_snapshot_is_stable(hmock, tmp_path):
    s = hmock({
        "a.yaml": json.dumps([_mock("f", "/snap", None, extra={"body_from_file": "snap.txt"})]),
        "snap.txt": "original",
    })
    assert s.request("GET", "/snap")[::2] == (200, "original")
    (tmp_path / "templates" / "snap.txt").write_text("changed")
    assert s.request("GET", "/snap")[::2] == (200, "original")


# ---------------------------------------------------------------------------
# templated headers
# ---------------------------------------------------------------------------

def test_all_header_values_are_templated(hmock):
    s = hmock({"a.yaml": json.dumps([
        _mock("h", "/hdr/:id", "ok", method="POST", headers={
            "Content-Type": "{{ if eq .HTTPPathParams.id \"x\" }}application/xml{{ else }}text/plain{{ end }}",
            "X-City": '{{ gJsonPath "user.address.city" .HTTPBody }}',
            "X-Sig": '{{ hmacSHA256 "s" .HTTPBody }}',
            "X-Static": "plain-value",
        }),
    ])})
    status, headers, body = s.request("POST", "/hdr/x", body=JSON_DOC)
    assert (status, body) == (200, "ok")
    assert headers["content-type"] == "application/xml"
    assert headers["x-city"] == "Paris"
    assert headers["x-sig"] == hmac.new(b"s", JSON_DOC.encode(), hashlib.sha256).hexdigest()
    assert headers["x-static"] == "plain-value"
    status, headers, _ = s.request("POST", "/hdr/y", body="{}")
    assert headers["content-type"] == "text/plain"
    assert headers["x-city"] == ""
