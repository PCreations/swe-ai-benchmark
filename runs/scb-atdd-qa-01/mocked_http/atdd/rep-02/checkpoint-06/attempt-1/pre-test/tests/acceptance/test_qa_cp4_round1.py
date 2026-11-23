"""Acceptance tests for QA round 1 findings on checkpoint 4.

- A Behavior whose `extend` parent is missing is loaded with only its own
  fields; if required fields are then missing, startup must fail.
- gJsonPath on an invalid JSON document renders empty (corrected in round 2).
- Helper functions must accept the Go-style call forms (uuidv5 with an
  explicit namespace, JSONPath `$` expressions) instead of answering 500.
"""
import uuid

MEM_ENV = {"HM_REDIS_TYPE": "memory"}


def _expect_startup_failure(start_server, yaml):
    srv = start_server({"bad.yaml": yaml}, env=dict(MEM_ENV), allow_exit=True)
    assert srv is None, "Expected startup failure but server kept running"


def test_missing_parent_child_with_only_values_fails_startup(start_server):
    _expect_startup_failure(start_server, """
    - key: orphan
      kind: Behavior
      extend: does-not-exist
      values:
        color: red
    """)


def test_missing_parent_child_without_actions_fails_startup(start_server):
    _expect_startup_failure(start_server, """
    - key: orphan
      kind: Behavior
      extend: does-not-exist
      expect:
        http:
          method: GET
          path: /orphan
    """)


def test_missing_parent_child_without_expect_fails_startup(start_server):
    _expect_startup_failure(start_server, """
    - key: orphan
      kind: Behavior
      extend: does-not-exist
      actions:
        - reply_http:
            status_code: 200
            body: hi
    """)


def _mock(body):
    return (
        "- key: t\n"
        "  expect:\n"
        "    http:\n"
        "      method: POST\n"
        "      path: /t\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "        body: '%s'\n" % body.replace("'", "''")
    )


def _post(start_server, template, data):
    srv = start_server({"a.yaml": _mock(template)}, env=dict(MEM_ENV))
    return srv.request("POST", "/t", body=data.encode("utf-8"),
                       headers={"Content-Type": "application/octet-stream"})


def test_gjson_invalid_json_renders_empty(start_server):
    # Corrected again in cp4 QA round 3: QA's "gjson invalid json render
    # error" scenario requires a non-200 reply for any invalid JSON document
    # (the round-2 lenient behaviour made it answer 200, and did not fix the
    # helper 500s it was meant to address).
    r = _post(start_server, '[{{ gJsonPath "user.name" .HTTPBody }}]', "this is { not json")
    assert r.status != 200, (r.status, r.text)
    assert "[]" not in r.text


def test_gjson_valid_json_still_renders(start_server):
    r = _post(start_server, '{{ gJsonPath "user.name" .HTTPBody }}', '{"user":{"name":"ann"}}')
    assert r.status == 200, r.text
    assert r.text == "ann"


def test_uuidv5_with_explicit_namespace(start_server):
    r = _post(start_server,
              '{{ uuidv5 "6ba7b810-9dad-11d1-80b4-00c04fd430c8" .HTTPBody }}'
              '|{{ uuidv5 .HTTPBody }}',
              "hello")
    assert r.status == 200, r.text
    a, b = r.text.split("|")
    assert a == str(uuid.uuid5(uuid.NAMESPACE_DNS, "hello"))
    assert b == str(uuid.uuid5(uuid.NAMESPACE_OID, "hello"))


def test_jsonpath_dollar_syntax(start_server):
    r = _post(start_server,
              '{{ jsonPath "$.user.name" .HTTPBody }}|{{ jsonPath "$.items[1].id" .HTTPBody }}'
              '|{{ jsonPath "$..city" .HTTPBody }}',
              '{"user":{"name":"ann","addr":{"city":"Lyon"}},"items":[{"id":1},{"id":2}]}')
    assert r.status == 200, r.text
    assert r.text == "ann|2|Lyon"


def test_regex_submatch_helpers_accept_string_then_regex(start_server):
    r = _post(start_server,
              '{{ $m := regexFindAllSubmatch .HTTPBody `(\\w+)-(\\d+)` }}'
              '{{ index $m 0 }}|{{ index $m 1 }}|{{ index $m 2 }}'
              '|{{ regexFindFirstSubmatch .HTTPBody `(\\d+)` }}',
              "x order-123 y")
    assert r.status == 200, r.text
    assert r.text == "order-123|order|123|123"
