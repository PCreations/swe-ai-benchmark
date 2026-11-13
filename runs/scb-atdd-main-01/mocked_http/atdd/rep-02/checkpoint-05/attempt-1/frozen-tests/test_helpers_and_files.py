"""Acceptance tests: richer template helpers, body_from_file, templated headers."""
import hashlib
import hmac
import html
import json
import uuid

import pytest


def mock(key, path, body=None, method="POST", headers=None, extra=None):
    """Build a YAML behavior using JSON-quoted strings (JSON is valid YAML)."""
    lines = [
        f"- key: {json.dumps(key)}",
        "  expect:",
        "    http:",
        f"      method: {method}",
        f"      path: {json.dumps(path)}",
        "  actions:",
        "    - reply_http:",
        "        status_code: 200",
        "        headers:",
    ]
    hdrs = {"Content-Type": "text/plain"}
    hdrs.update(headers or {})
    for k, v in hdrs.items():
        lines.append(f"          {k}: {json.dumps(v)}")
    if body is not None:
        lines.append(f"        body: {json.dumps(body)}")
    for k, v in (extra or {}).items():
        lines.append(f"        {k}: {json.dumps(v)}")
    return "\n".join(lines) + "\n"


def render_with_body(start_server, tmpl, req_body=b""):
    s = start_server({"t.yaml": mock("t", "/t", tmpl)})
    return s.request("POST", "/t", body=req_body)


# ---------------------------------------------------------------------------
# gJsonPath
# ---------------------------------------------------------------------------

GJSON_DATA = json.dumps(
    {
        "context": {"type": "order", "count": 42, "ok": True},
        "user": {"address": {"city": "Paris"}},
        "items": [{"id": 1}, {"id": 2}, {"id": 3}],
        "users": [{"name": "ann"}, {"name": "bob"}],
        "tags": ["x", "y"],
    },
    separators=(",", ":"),
).encode()

GJSON_CASES = [
    ("context.type", "order"),
    ("user.address.city", "Paris"),
    ("context.count", "42"),
    ("context.ok", "true"),
    ("users.1.name", "bob"),
    ("tags.0", "x"),
    ("items.#", "3"),
    ("items.#.id", "[1,2,3]"),
    ("items.0", '{"id":1}'),
    ("no.such.field", ""),
    ("items.9", ""),
]


@pytest.mark.parametrize("expr,expected", GJSON_CASES, ids=[c[0] for c in GJSON_CASES])
def test_gjsonpath(start_server, expr, expected):
    r = render_with_body(start_server, '{{ gJsonPath "%s" .HTTPBody }}' % expr, GJSON_DATA)
    assert r.status == 200, r.text
    assert r.text == expected


def test_gjsonpath_empty_data(start_server):
    r = render_with_body(start_server, '[{{ gJsonPath "a.b" .HTTPBody }}]', b"")
    assert r.status == 200, r.text
    assert r.text == "[]"


def test_gjsonpath_invalid_json_is_render_error(start_server):
    r = render_with_body(start_server, '{{ gJsonPath "a" .HTTPBody }}', b"{not json")
    assert r.status != 200
    assert r.status >= 500


def test_gjsonpath_in_condition(start_server):
    yaml = (
        "- key: order\n"
        "  expect:\n"
        "    condition: '{{ eq (gJsonPath \"context.type\" .HTTPBody) \"order\" }}'\n"
        "    http:\n"
        "      method: POST\n"
        "      path: /c\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 201\n"
        "        body: is-order\n"
        + mock("other", "/c", "other")
    )
    s = start_server({"c.yaml": yaml})
    r = s.request("POST", "/c", body=GJSON_DATA)
    assert (r.status, r.text) == (201, "is-order")
    r = s.request("POST", "/c", body=b'{"context":{"type":"refund"}}')
    assert (r.status, r.text) == (200, "other")


# ---------------------------------------------------------------------------
# jsonPath (XPath-style over JSON)
# ---------------------------------------------------------------------------

JSONQ_DATA = b'{"foo":"bar","num":7,"nested":{"deep":{"bar":"baz"}}}'

JSONQ_CASES = [
    ("foo", "bar"),
    ("num", "7"),
    ("//bar", "baz"),
    ("nested/deep/bar", "baz"),
    ("//missing", ""),
]


@pytest.mark.parametrize("expr,expected", JSONQ_CASES, ids=[c[0] for c in JSONQ_CASES])
def test_jsonpath(start_server, expr, expected):
    r = render_with_body(start_server, '[{{ jsonPath "%s" .HTTPBody }}]' % expr, JSONQ_DATA)
    assert r.status == 200, r.text
    assert r.text == f"[{expected}]"


def test_jsonpath_empty_data(start_server):
    r = render_with_body(start_server, '[{{ jsonPath "foo" .HTTPBody }}]', b"")
    assert r.status == 200, r.text
    assert r.text == "[]"


# ---------------------------------------------------------------------------
# xmlPath
# ---------------------------------------------------------------------------

XML_DATA = b"<root><user id=\"u1\"><name>Ann</name><age>30</age></user><user><name>Bob</name></user></root>"

XML_CASES = [
    ("//name", "Ann"),
    ("/root/user/age", "30"),
    ("/root/user[2]/name", "Bob"),
    ("//nothing", ""),
]


@pytest.mark.parametrize("expr,expected", XML_CASES, ids=[c[0] for c in XML_CASES])
def test_xmlpath(start_server, expr, expected):
    r = render_with_body(start_server, '[{{ xmlPath "%s" .HTTPBody }}]' % expr, XML_DATA)
    assert r.status == 200, r.text
    assert r.text == f"[{expected}]"


def test_xmlpath_empty_data(start_server):
    r = render_with_body(start_server, '[{{ xmlPath "//name" .HTTPBody }}]', b"")
    assert r.status == 200, r.text
    assert r.text == "[]"


# ---------------------------------------------------------------------------
# uuidv5, hmacSHA256
# ---------------------------------------------------------------------------

def test_uuidv5_deterministic(start_server):
    s = start_server({"t.yaml": mock("t", "/t", '{{ uuidv5 "hello" }}|{{ uuidv5 .HTTPBody }}')})
    expected = f"{uuid.uuid5(uuid.NAMESPACE_OID, 'hello')}|{uuid.uuid5(uuid.NAMESPACE_OID, 'abc-123')}"
    r1 = s.request("POST", "/t", body=b"abc-123")
    r2 = s.request("POST", "/t", body=b"abc-123")
    assert r1.status == 200, r1.text
    assert r1.text == expected
    assert r2.text == expected


def test_hmac_sha256(start_server):
    r = render_with_body(start_server, '{{ hmacSHA256 "s3cret" .HTTPBody }}', b"message body")
    expected = hmac.new(b"s3cret", b"message body", hashlib.sha256).hexdigest()
    assert r.status == 200, r.text
    assert r.text == expected


# ---------------------------------------------------------------------------
# regex helpers
# ---------------------------------------------------------------------------

def test_regex_find_all_submatch(start_server):
    tmpl = (
        '{{ $m := regexFindAllSubmatch "([a-z]+)@([a-z]+)" "x foo@bar y baz@qux" }}'
        '{{ len $m }}|{{ index $m 0 }}|{{ index $m 1 }}|{{ index $m 2 }}'
    )
    r = render_with_body(start_server, tmpl)
    assert r.status == 200, r.text
    assert r.text == "3|foo@bar|foo|bar"


def test_regex_find_all_submatch_no_match(start_server):
    r = render_with_body(start_server, '{{ len (regexFindAllSubmatch "([0-9]+)" "abc") }}')
    assert r.status == 200, r.text
    assert r.text == "0"


@pytest.mark.parametrize(
    "pattern,subject,expected",
    [
        ("id=([0-9]+)", "a id=12 b id=34", "12"),
        ("([a-z]+)-([0-9]+)", "zz abc-99", "abc"),
        ("id=([0-9]+)", "nothing here", ""),
        ("[0-9]+", "abc 123", ""),
    ],
    ids=["first-match", "first-group", "no-match", "no-groups"],
)
def test_regex_find_first_submatch(start_server, pattern, subject, expected):
    r = render_with_body(start_server, '[{{ regexFindFirstSubmatch "%s" "%s" }}]' % (pattern, subject))
    assert r.status == 200, r.text
    assert r.text == f"[{expected}]"


# ---------------------------------------------------------------------------
# isLastIndex, htmlEscapeString
# ---------------------------------------------------------------------------

def test_is_last_index(start_server):
    tmpl = (
        '{{ $l := splitList "," "a,b,c" }}['
        '{{ range $i, $v := $l }}"{{ $v }}"{{ if not (isLastIndex $i $l) }},{{ end }}{{ end }}]'
        '|{{ isLastIndex 2 $l }}|{{ isLastIndex 1 $l }}|{{ isLastIndex 3 $l }}'
    )
    r = render_with_body(start_server, tmpl)
    assert r.status == 200, r.text
    assert r.text == '["a","b","c"]|true|false|false'


def test_html_escape_string(start_server):
    original = "<a href=\"x\">Tom & 'Jerry'</a>"
    r = render_with_body(start_server, "{{ htmlEscapeString .HTTPBody }}", original.encode())
    assert r.status == 200, r.text
    out = r.text
    for ch in "<>\"'":
        assert ch not in out, out
    assert "&lt;" in out and "&gt;" in out and "&amp;" in out
    assert out.count("&") == out.count(";")
    assert html.unescape(out) == original


def test_html_escape_string_plain_text_unchanged(start_server):
    r = render_with_body(start_server, '{{ htmlEscapeString "plain text 123" }}')
    assert r.text == "plain text 123"


# ---------------------------------------------------------------------------
# body_from_file
# ---------------------------------------------------------------------------

FILE_TMPL = '{"path":"{{ .HTTPPath }}","name":"{{ gJsonPath "name" .HTTPBody }}","h":"{{ .HTTPHeader.Get "X-A" }}"}'


def test_body_from_file_rendered_with_request_context(start_server):
    s = start_server(
        {
            "t.yaml": mock("t", "/f", extra={"body_from_file": "bodies/resp.json.tpl"}),
            "bodies/resp.json.tpl": FILE_TMPL,
        }
    )
    r = s.request("POST", "/f?q=1", headers={"X-A": "hv"}, body=b'{"name":"ann"}')
    assert r.status == 200, r.text
    assert r.text == '{"path":"/f?q=1","name":"ann","h":"hv"}'
    assert r.headers["content-length"] == str(len(r.body))
    r = s.request("POST", "/f", headers={"X-A": "other"}, body=b'{"name":"bob"}')
    assert r.text == '{"path":"/f","name":"bob","h":"other"}'


def test_body_from_file_top_level_file(start_server):
    s = start_server(
        {
            "t.yaml": mock("t", "/f", method="GET", extra={"body_from_file": "plain.txt"}),
            "plain.txt": "line one\nline two {{ upper \"x\" }}\n",
        }
    )
    r = s.get("/f")
    assert r.status == 200, r.text
    assert r.text == "line one\nline two X\n"


def test_body_takes_precedence_over_body_from_file(start_server):
    s = start_server(
        {
            "t.yaml": mock("t", "/f", body="inline {{ .HTTPBody }}", extra={"body_from_file": "f.tpl"}),
            "f.tpl": "from file",
        }
    )
    r = s.request("POST", "/f", body=b"B")
    assert r.status == 200, r.text
    assert r.text == "inline B"


def test_empty_body_falls_back_to_body_from_file(start_server):
    s = start_server(
        {
            "t.yaml": mock("t", "/f", body="", extra={"body_from_file": "f.tpl"}),
            "f.tpl": "from file {{ .HTTPBody }}",
        }
    )
    r = s.request("POST", "/f", body=b"B")
    assert r.status == 200, r.text
    assert r.text == "from file B"


def test_body_from_file_is_snapshot(start_server):
    s = start_server(
        {
            "t.yaml": mock("t", "/f", method="GET", extra={"body_from_file": "f.tpl"}),
            "f.tpl": "original",
        }
    )
    assert s.get("/f").text == "original"
    tdir = s.log_path.parent / "mocks"
    (tdir / "f.tpl").write_text("modified")
    r = s.get("/f")
    assert r.status == 200
    assert r.text == "original"


def test_body_from_file_with_default_templates_dir(start_server):
    s = start_server(
        {
            "t.yaml": mock("t", "/f", method="GET", extra={"body_from_file": "data/x.tpl"}),
            "data/x.tpl": "{{ add 1 2 }}",
        },
        use_default_dir=True,
    )
    r = s.get("/f")
    assert r.status == 200, r.text
    assert r.text == "3"


def test_body_from_file_render_error(start_server):
    s = start_server(
        {
            "t.yaml": mock("t", "/f", extra={"body_from_file": "f.tpl"}),
            "f.tpl": '{{ gJsonPath "a" .HTTPBody }}',
        }
    )
    r = s.request("POST", "/f", body=b"{oops")
    assert r.status >= 500


# ---------------------------------------------------------------------------
# Templated headers
# ---------------------------------------------------------------------------

def test_headers_are_templated(start_server):
    s = start_server(
        {
            "t.yaml": mock(
                "t",
                "/h",
                body="ok",
                headers={
                    "X-Echo": '{{ .HTTPHeader.Get "X-In" | upper }}',
                    "X-Id": '{{ gJsonPath "id" .HTTPBody }}',
                    "X-Sig": '{{ hmacSHA256 "k" .HTTPBody }}',
                    "X-Static": "plain",
                },
            )
        }
    )
    body = b'{"id":"abc"}'
    r = s.request("POST", "/h", headers={"X-In": "hello"}, body=body)
    assert r.status == 200, r.text
    assert r.text == "ok"
    assert r.headers["x-echo"] == "HELLO"
    assert r.headers["x-id"] == "abc"
    assert r.headers["x-sig"] == hmac.new(b"k", body, hashlib.sha256).hexdigest()
    assert r.headers["x-static"] == "plain"


def test_content_type_header_templated(start_server):
    s = start_server(
        {
            "t.yaml": mock(
                "t",
                "/h",
                method="GET",
                body="{}",
                headers={"Content-Type": '{{ printf "application/%s" "json" }}'},
            )
        }
    )
    r = s.get("/h")
    assert r.headers["content-type"] == "application/json"
