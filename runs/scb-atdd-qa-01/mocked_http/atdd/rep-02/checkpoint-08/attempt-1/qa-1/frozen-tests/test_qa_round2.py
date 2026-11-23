"""Acceptance tests reproducing QA round 2 findings (checkpoint 1).

YAML strings are written without indentation on purpose so that literal tab
characters are not disturbed by textwrap.dedent in the fixture.
"""
import time

HTTP_LOG_FIELDS = ("http_path", "http_method", "http_host", "http_req", "http_res")


def _find_http_log(srv, path_prefix, timeout):
    recs = srv.wait_for_log(
        lambda r: str(r.get("http_path", "")).startswith(path_prefix)
        and all(f in r for f in HTTP_LOG_FIELDS),
        timeout=timeout,
    )
    return recs[0] if recs else None


# ------------------------------------------------- http log required fields


def test_http_log_emitted_once_response_is_sent_even_if_actions_continue(start_server):
    # The response is written by reply_http; a long sleep action follows.
    # The request/response pair must be logged when the response goes out,
    # not only after all remaining actions finished.
    yaml = (
        "- key: slowtail\n"
        "  expect:\n"
        "    http:\n"
        "      method: GET\n"
        "      path: /slowtail\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        body: done\n"
        "    - sleep:\n"
        "        duration: 40s\n"
    )
    srv = start_server({"slow.yaml": yaml})
    started = time.monotonic()
    r = srv.get("/slowtail")
    assert r.status == 200
    assert r.text == "done"
    assert time.monotonic() - started < 10
    rec = _find_http_log(srv, "/slowtail", timeout=8.0)
    assert rec is not None, srv.log_text()
    assert rec["http_method"] == "GET"
    assert rec["http_res"] == "done"
    assert "127.0.0.1" in str(rec["http_host"])


def test_http_log_fields_present_for_unmatched_request(start_server):
    yaml = (
        "- key: other\n"
        "  expect:\n"
        "    http:\n"
        "      method: GET\n"
        "      path: /other\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        body: x\n"
    )
    srv = start_server({"o.yaml": yaml})
    r = srv.get("/missing")
    assert r.status == 404
    assert r.text == "not found"
    rec = _find_http_log(srv, "/missing", timeout=8.0)
    assert rec is not None, srv.log_text()
    assert rec["http_res"] == "not found"


# ------------------------------------------ whitespace in body templates


def test_body_template_plain_scalar_continuation_indented_with_tabs(start_server):
    # Continuation line of a multi-line plain scalar indented with tabs only.
    # The template engine treats tabs/newlines as spaces, so the mock must load
    # and render 'p=' followed by the request path.
    yaml = (
        "- key: tabcont\n"
        "  expect:\n"
        "    http:\n"
        "      method: GET\n"
        "      path: /tabcont\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "        body: p={{\n"
        "\t\t\t\t.HTTPPath }}\n"
    )
    srv = start_server({"tabcont.yaml": yaml})
    r = srv.get("/tabcont")
    assert r.status == 200
    assert r.text == "p=/tabcont"
