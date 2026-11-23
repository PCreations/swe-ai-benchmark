"""Acceptance tests for checkpoint 2: richer template helpers, file-backed
response bodies and templated headers."""
import hashlib
import hmac
import json
import uuid


def _mock(key, path, body, headers=None, method="POST", extra_reply=""):
    hdrs = headers or {"Content-Type": "text/plain"}
    hlines = "".join(
        "          %s: '%s'\n" % (k, v.replace("'", "''")) for k, v in hdrs.items()
    )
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
        "%s"
        "        body: '%s'\n"
        "%s"
    ) % (key, method, path, hlines, body.replace("'", "''"), extra_reply)


def _post(start_server, template, data=""):
    srv = start_server({"a.yaml": _mock("t", "/t", template)})
    r = srv.request("POST", "/t", body=data.encode("utf-8"),
                    headers={"Content-Type": "application/octet-stream"})
    return r


def _render(start_server, template, data=""):
    r = _post(start_server, template, data)
    assert r.status == 200, r.text
    return r.text


# ---------------------------------------------------------------- jsonPath

JSON_DOC = json.dumps({
    "foo": "top",
    "user": {"name": "Alice", "address": {"city": "Paris"}},
    "deep": {"inner": {"bar": "found-bar"}},
})


def test_jsonpath_top_level_and_descendant(start_server):
    out = _render(start_server,
                  '[{{ jsonPath "foo" .HTTPBody }}]'
                  '[{{ jsonPath "//bar" .HTTPBody }}]'
                  '[{{ jsonPath "//city" .HTTPBody }}]',
                  JSON_DOC)
    assert out == "[top][found-bar][Paris]"


def test_jsonpath_no_match_and_empty_data(start_server):
    out = _render(start_server,
                  '[{{ jsonPath "//missing" .HTTPBody }}]'
                  '[{{ jsonPath "foo" "" }}]',
                  JSON_DOC)
    assert out == "[][]"


# ---------------------------------------------------------------- gJsonPath

GJSON_DOC = json.dumps({
    "context": {"type": "order"},
    "user": {"address": {"city": "Lyon"}},
    "items": [{"id": 1}, {"id": 2}, {"id": 3}],
    "users": [{"name": "ann"}, {"name": "bob"}],
    "count": 42,
})


def test_gjsonpath_nested_fields(start_server):
    out = _render(start_server,
                  '{{ gJsonPath "context.type" .HTTPBody }}|'
                  '{{ gJsonPath "user.address.city" .HTTPBody }}|'
                  '{{ gJsonPath "count" .HTTPBody }}',
                  GJSON_DOC)
    assert out == "order|Lyon|42"


def test_gjsonpath_array_index(start_server):
    out = _render(start_server,
                  '{{ gJsonPath "users.1.name" .HTTPBody }}|'
                  '{{ gJsonPath "items.0.id" .HTTPBody }}',
                  GJSON_DOC)
    assert out == "bob|1"


def test_gjsonpath_array_index_returns_object_value(start_server):
    out = _render(start_server, '{{ gJsonPath "items.0" .HTTPBody }}', GJSON_DOC)
    assert json.loads(out) == {"id": 1}


def test_gjsonpath_array_count_and_wildcard(start_server):
    out = _render(start_server,
                  '{{ gJsonPath "items.#" .HTTPBody }}|'
                  '{{ gJsonPath "items.#.id" .HTTPBody }}',
                  GJSON_DOC)
    count, ids = out.split("|")
    assert count == "3"
    assert json.loads(ids) == [1, 2, 3]


def test_gjsonpath_no_match_and_empty_data(start_server):
    out = _render(start_server,
                  '[{{ gJsonPath "nope.nothing" .HTTPBody }}]'
                  '[{{ gJsonPath "context.type" "" }}]',
                  GJSON_DOC)
    assert out == "[][]"


def test_gjsonpath_invalid_json_is_render_error(start_server):
    # QA (checkpoint 2 scenario "gjson invalid json render error"): calling
    # gJsonPath on a document that is not valid JSON is a template render
    # error, so the reply is not a 200.
    r = _post(start_server, '[{{ gJsonPath "a" .HTTPBody }}]MARK', "{not json")
    assert r.status != 200, (r.status, r.text)
    assert "MARK" not in r.text


# ---------------------------------------------------------------- xmlPath

XML_DOC = (
    '<?xml version="1.0"?>'
    '<library><book id="1"><title>Dune</title></book>'
    '<book id="2"><title>Emma</title></book></library>'
)


def test_xmlpath_queries(start_server):
    out = _render(start_server,
                  '{{ xmlPath "//book[@id=\'2\']/title" .HTTPBody }}|'
                  '{{ xmlPath "/library/book/title" .HTTPBody }}',
                  XML_DOC)
    assert out == "Emma|Dune"


def test_xmlpath_no_match_and_empty_data(start_server):
    out = _render(start_server,
                  '[{{ xmlPath "//author" .HTTPBody }}]'
                  '[{{ xmlPath "//title" "" }}]',
                  XML_DOC)
    assert out == "[][]"


# ---------------------------------------------------------------- uuidv5


def test_uuidv5_deterministic_oid_namespace(start_server):
    out = _render(start_server,
                  '{{ uuidv5 "hello" }}|{{ uuidv5 "hello" }}|{{ uuidv5 .HTTPBody }}',
                  "some-body")
    a, b, c = out.split("|")
    assert a == b == str(uuid.uuid5(uuid.NAMESPACE_OID, "hello"))
    assert c == str(uuid.uuid5(uuid.NAMESPACE_OID, "some-body"))


# ---------------------------------------------------------------- regex helpers


def test_regex_find_all_submatch(start_server):
    out = _render(start_server,
                  '{{ $m := regexFindAllSubmatch `(\\w+)@(\\w+)\\.com` .HTTPBody }}'
                  '{{ len $m }}|{{ index $m 0 }}|{{ index $m 1 }}|{{ index $m 2 }}',
                  "mail ann@foo.com and bob@bar.com")
    assert out == "3|ann@foo.com|ann|foo"


def test_regex_find_first_submatch(start_server):
    out = _render(start_server,
                  '[{{ regexFindFirstSubmatch `id=(\\d+)` .HTTPBody }}]'
                  '[{{ regexFindFirstSubmatch `zzz(\\d+)` .HTTPBody }}]'
                  '[{{ regexFindFirstSubmatch `id=\\d+` .HTTPBody }}]',
                  "x id=123 y id=456")
    assert out == "[123][][]"


# ---------------------------------------------------------------- hmacSHA256


def test_hmac_sha256_hex(start_server):
    out = _render(start_server, '{{ hmacSHA256 "my-secret" .HTTPBody }}', "payload-data")
    expected = hmac.new(b"my-secret", b"payload-data", hashlib.sha256).hexdigest()
    assert out == expected


# ---------------------------------------------------------------- isLastIndex


def test_is_last_index_in_range(start_server):
    out = _render(start_server,
                  '{{ $a := splitList "," .HTTPBody }}'
                  '[{{ range $i, $e := $a }}"{{ $e }}"'
                  '{{ if not (isLastIndex $i $a) }},{{ end }}{{ end }}]',
                  "x,y,z")
    assert json.loads(out) == ["x", "y", "z"]


def test_is_last_index_values(start_server):
    out = _render(start_server,
                  '{{ $a := splitList "," "a,b,c" }}'
                  '{{ isLastIndex 2 $a }}|{{ isLastIndex 1 $a }}|{{ isLastIndex 0 $a }}')
    assert out == "true|false|false"


# ---------------------------------------------------------------- htmlEscapeString


def test_html_escape_string(start_server):
    out = _render(start_server, '{{ htmlEscapeString .HTTPBody }}',
                  "<a href=\"x\">'T&J'</a>")
    for q in ("&#34;", "&quot;"):
        out = out.replace(q, "\x01")
    for q in ("&#39;", "&#x27;", "&apos;"):
        out = out.replace(q, "\x02")
    assert out == "&lt;a href=\x01x\x01&gt;\x02T&amp;J\x02&lt;/a&gt;"


def test_html_escape_string_plain_text_unchanged(start_server):
    out = _render(start_server, '{{ htmlEscapeString "plain text 123" }}')
    assert out == "plain text 123"


# ---------------------------------------------------------------- body_from_file

FILE_MOCK = """
- key: from-file
  expect:
    http:
      method: POST
      path: /file/:id
  actions:
    - reply_http:
        status_code: 201
        headers:
          Content-Type: application/json
        body_from_file: bodies/resp.json.tpl
"""


def test_body_from_file_rendered_with_request_context(start_server):
    srv = start_server({
        "mock.yaml": FILE_MOCK,
        "bodies/resp.json.tpl":
            '{"id": "{{ .HTTPContext.Param "id" }}", '
            '"name": "{{ gJsonPath "user.name" .HTTPBody }}", '
            '"hdr": "{{ .HTTPHeader.Get "X-Req" }}", '
            '"u": "{{ uuidv5 "k" }}"}',
    })
    r = srv.request("POST", "/file/77", body=b'{"user": {"name": "Zoe"}}',
                    headers={"X-Req": "abc"})
    assert r.status == 201, r.text
    assert json.loads(r.text) == {
        "id": "77", "name": "Zoe", "hdr": "abc",
        "u": str(uuid.uuid5(uuid.NAMESPACE_OID, "k")),
    }
    assert r.headers["content-type"] == "application/json"
    assert r.headers["content-length"] == str(len(r.body))


def test_body_from_file_snapshot_is_stable(start_server, tmp_path):
    srv = start_server({
        "mock.yaml": FILE_MOCK,
        "bodies/resp.json.tpl": 'v1-{{ .HTTPContext.Param "id" }}',
    }, env={"HM_TEMPLATES_DIR_HOT_RELOAD": "false"})
    # Checkpoint 6: hot reload (on by default) makes filesystem edits visible,
    # so the snapshot guarantee is checked with hot reload disabled.
    r1 = srv.request("POST", "/file/1", body=b"")
    assert r1.status == 201
    assert r1.text == "v1-1"
    # Changing the file on disk must not affect the loaded configuration.
    tfile = tmp_path / "run1" / "templates" / "bodies" / "resp.json.tpl"
    assert tfile.exists()
    tfile.write_text("v2-changed", encoding="utf-8")
    r2 = srv.request("POST", "/file/2", body=b"")
    assert r2.status == 201
    assert r2.text == "v1-2"


def test_body_takes_precedence_over_body_from_file_when_non_empty(start_server):
    mock = """
    - key: both
      expect:
        http:
          method: GET
          path: /both
      actions:
        - reply_http:
            status_code: 200
            headers:
              Content-Type: text/plain
            body: inline-body
            body_from_file: f.txt
    - key: empty-body
      expect:
        http:
          method: GET
          path: /empty
      actions:
        - reply_http:
            status_code: 200
            headers:
              Content-Type: text/plain
            body: ""
            body_from_file: f.txt
    """
    srv = start_server({"m.yaml": mock, "f.txt": "file-{{ .HTTPPath }}"})
    r = srv.get("/both")
    assert r.status == 200
    assert r.text == "inline-body"
    r = srv.get("/empty")
    assert r.status == 200
    assert r.text == "file-/empty"


def test_body_from_file_alone_without_body_key(start_server):
    mock = """
    - key: only-file
      expect:
        http:
          method: GET
          path: /only
      actions:
        - reply_http:
            status_code: 200
            headers:
              Content-Type: text/plain
            body_from_file: sub/dir/x.txt
    """
    srv = start_server({"m.yaml": mock,
                        "sub/dir/x.txt": "q={{ .HTTPContext.QueryParam \"q\" }}"})
    r = srv.get("/only?q=hello")
    assert r.status == 200
    assert r.text == "q=hello"


# ---------------------------------------------------------------- templated headers


def test_all_header_values_rendered_as_templates(start_server):
    srv = start_server({"a.yaml": _mock(
        "h", "/h", "ok",
        headers={
            "Content-Type": '{{ if eq (.HTTPHeader.Get "Accept") "text/plain" }}text/plain{{ else }}application/json{{ end }}',
            "X-Sig": '{{ hmacSHA256 "k" .HTTPBody }}',
            "X-Id": '{{ uuidv5 .HTTPBody }}',
            "X-City": '{{ gJsonPath "city" .HTTPBody }}',
        })})
    body = '{"city": "Nice"}'
    r = srv.request("POST", "/h", body=body.encode(), headers={"Accept": "text/plain"})
    assert r.status == 200, r.text
    assert r.headers["content-type"] == "text/plain"
    assert r.headers["x-sig"] == hmac.new(b"k", body.encode(), hashlib.sha256).hexdigest()
    assert r.headers["x-id"] == str(uuid.uuid5(uuid.NAMESPACE_OID, body))
    assert r.headers["x-city"] == "Nice"
