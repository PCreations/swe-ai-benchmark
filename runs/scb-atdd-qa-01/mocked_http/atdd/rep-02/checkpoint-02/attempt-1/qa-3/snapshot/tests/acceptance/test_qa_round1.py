"""Acceptance tests reproducing QA round 1 findings (checkpoint 1).

YAML strings are written without indentation on purpose so that literal tab
characters are not disturbed by textwrap.dedent in the fixture.
"""


def _behavior(key, method, path, expect_extra, body_line, status=200):
    return (
        "- key: %s\n"
        "  expect:\n"
        "%s"
        "    http:\n"
        "      method: %s\n"
        "      path: %s\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: %d\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "%s"
    ) % (key, expect_extra, method, path, status, body_line)


# ------------------------------------------------- http log required fields


def test_http_log_has_required_fields_with_request_and_response_bodies(start_server):
    yaml = _behavior("logged", "POST", "/log/:id", "",
                     "        body: res-payload\n")
    srv = start_server({"log.yaml": yaml})
    r = srv.request("POST", "/log/42?x=1", body=b"req-payload",
                    headers={"Content-Type": "text/plain"})
    assert r.status == 200
    assert r.text == "res-payload"

    def is_req_log(rec):
        return rec.get("http_method") == "POST" and rec.get("http_req") == "req-payload"

    recs = srv.wait_for_log(is_req_log)
    assert recs, srv.log_text()
    rec = recs[0]
    for field in ("http_path", "http_method", "http_host", "http_req", "http_res"):
        assert field in rec, rec
    assert rec["level"] == "info", rec
    assert rec["http_res"] == "res-payload", rec
    assert str(rec["http_path"]).startswith("/log/"), rec
    assert "127.0.0.1" in str(rec["http_host"]), rec


# ------------------------------------------ whitespace in body templates


def test_body_template_with_literal_tabs_in_plain_scalar(start_server):
    # Literal tab characters inside a plain YAML scalar (valid YAML 1.2).
    yaml = _behavior("tabbody", "GET", "/wb", "",
                     "        body: path={{\t.HTTPPath\t}}\n")
    srv = start_server({"wb.yaml": yaml})
    r = srv.get("/wb")
    assert r.status == 200
    assert r.text == "path=/wb"


def test_body_template_multiline_with_tab_indented_continuation(start_server):
    # Multi-line plain scalar whose continuation lines start with a tab after
    # the indentation (valid YAML 1.2); folds to 'path={{ .HTTPPath }}'.
    yaml = _behavior("mlbody", "GET", "/wb2", "",
                     "        body: path={{\n"
                     "          \t.HTTPPath\n"
                     "          \t}}\n")
    srv = start_server({"wb2.yaml": yaml})
    r = srv.get("/wb2")
    assert r.status == 200
    assert r.text == "path=/wb2"


# ------------------------------------------ whitespace in conditions


def test_condition_literal_block_with_newlines_and_tabs(start_server):
    cond = ("    condition: |\n"
            "      {{\n"
            "      \teq (.HTTPHeader.Get \"X-A\")\n"
            "      \t\"1\"\n"
            "      }}\n")
    yaml = _behavior("blk", "GET", "/wc", cond, "        body: block\n")
    srv = start_server({"wc.yaml": yaml})
    ok = srv.get("/wc", headers={"X-A": "1"})
    assert ok.status == 200
    assert ok.text == "block"
    assert srv.get("/wc", headers={"X-A": "2"}).status == 404


def test_condition_folded_block(start_server):
    cond = ("    condition: >\n"
            "      {{ .HTTPHeader.Get \"X-A\"\n"
            "      | eq \"1\" }}\n")
    yaml = _behavior("fold", "GET", "/wf", cond, "        body: folded\n")
    srv = start_server({"wf.yaml": yaml})
    ok = srv.get("/wf", headers={"X-A": "1"})
    assert ok.status == 200
    assert ok.text == "folded"
    assert srv.get("/wf", headers={"X-A": "2"}).status == 404
