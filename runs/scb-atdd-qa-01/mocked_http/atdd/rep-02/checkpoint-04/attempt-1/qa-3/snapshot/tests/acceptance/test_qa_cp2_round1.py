"""Acceptance tests reproducing QA round 1 findings for checkpoint 2.

YAML is written without indentation so literal tabs survive textwrap.dedent.
"""
import hashlib
import hmac


def _mock(key, path, body_yaml_line, method="POST"):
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
        "%s"
    ) % (key, method, path, body_yaml_line)


def _render(start_server, template, data=""):
    body_line = "        body: '%s'\n" % template.replace("'", "''")
    srv = start_server({"a.yaml": _mock("t", "/t", body_line)})
    r = srv.request("POST", "/t", body=data.encode("utf-8"),
                    headers={"Content-Type": "application/octet-stream"})
    assert r.status == 200, r.text
    return r.text


# ------------------------------------- helpers combined with sprig list funcs


def test_regex_find_all_submatch_index_ordering_with_first_and_last(start_server):
    # Index 0 is the full match, the following entries are the groups in
    # order; sprig's first/last/rest operate on the returned list.
    out = _render(
        start_server,
        '{{ $m := regexFindAllSubmatch `(\\w+)-(\\d+)` .HTTPBody }}'
        '{{ first $m }}|{{ last $m }}|{{ join "," (rest $m) }}'
        '|{{ range $i, $g := $m }}{{ $i }}={{ $g }};{{ end }}',
        "x order-123 item-456",
    )
    assert out == "order-123|123|order,123|0=order-123;1=order;2=123;"


def test_regex_find_all_submatch_no_match_with_first(start_server):
    out = _render(
        start_server,
        '{{ $m := regexFindAllSubmatch `zzz(\\d+)` .HTTPBody }}'
        '[{{ len $m }}][{{ default "none" (first $m) }}]',
        "no digits here",
    )
    assert out == "[0][none]"


def test_helpers_gjson_regex_and_hmac_with_sprig_functions(start_server):
    payload = '{"order": {"id": "ord-77", "items": [{"sku": "A"}, {"sku": "B"}]}}'
    out = _render(
        start_server,
        '{{ gJsonPath "order.items.#" .HTTPBody }}'
        '|{{ gJsonPath "order.items.1.sku" .HTTPBody }}'
        '|{{ last (regexFindAllSubmatch `ord-(\\d+)` (gJsonPath "order.id" .HTTPBody)) }}'
        '|{{ regexFind `ord-\\d+` .HTTPBody }}'
        '|{{ hmacSHA256 "k" (gJsonPath "order.id" .HTTPBody) }}',
        payload,
    )
    expected_mac = hmac.new(b"k", b"ord-77", hashlib.sha256).hexdigest()
    assert out == "2|B|77|ord-77|" + expected_mac


def test_additional_helpers_with_sprig_functions(start_server):
    out = _render(
        start_server,
        '{{ $a := splitList "," .HTTPBody }}'
        '{{ range $i, $e := $a }}{{ htmlEscapeString $e }}'
        '{{ if not (isLastIndex $i $a) }}+{{ end }}{{ end }}'
        '|{{ first $a }}|{{ last $a }}'
        '|{{ regexReplaceAll `\\d` (last $a) "#" }}',
        "<a>,b&c,d1",
    )
    assert out == "&lt;a&gt;+b&amp;c+d1|<a>|d1|d#"


# ------------------------------------------------- checkpoint 1 regressions


def test_http_log_path_field_excludes_query_string(start_server):
    srv = start_server({"p.yaml": _mock("ping", "/ping", "        body: OK\n",
                                        method="GET")})
    r = srv.get("/ping?trace=1")
    assert r.status == 200
    assert r.text == "OK"
    recs = srv.wait_for_log(
        lambda rec: rec.get("http_method") == "GET" and rec.get("http_path") == "/ping"
        and all(f in rec for f in ("http_host", "http_req", "http_res")),
        timeout=8.0,
    )
    assert recs, srv.log_text()
    assert recs[0]["http_res"] == "OK"


def test_body_template_plain_scalar_with_tab_only_blank_line(start_server):
    # A tab-only line inside a multi-line plain scalar is an empty line in
    # YAML 1.2; the folded template must load and render the request path.
    body = ("        body: p={{ .HTTPPath\n"
            "\t\n"
            "          }}\n")
    srv = start_server({"ws.yaml": _mock("ws", "/wsblank", body, method="GET")})
    r = srv.get("/wsblank")
    assert r.status == 200
    assert r.text == "p=/wsblank"
