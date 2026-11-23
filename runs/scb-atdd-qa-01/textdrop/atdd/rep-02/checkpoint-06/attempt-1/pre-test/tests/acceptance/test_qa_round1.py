"""Acceptance tests reproducing QA round 1 failures (markdown / JSON checkpoint)."""

import json
import re

import pytest

NOTE_LOCATION_RE = re.compile(r"^/n/([A-Za-z0-9]{4,12})$")


def post_json(server, payload):
    return server.request(
        "POST",
        "/submit",
        body=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )


def view(server, r):
    assert r.status == 302, (r.status, r.body[:500])
    m = NOTE_LOCATION_RE.match(r.header("Location") or "")
    assert m, r.header("Location")
    page = server.get(f"/n/{m.group(1)}")
    assert page.status == 200
    return page.text


def render_md(server, source):
    return view(server, post_json(server, {"body": source, "mode": "markdown"}))


# QA: "json submission defaults to plain text when mode missing or empty"
# A plain-text note page must not contain any heading element: the content
# is shown verbatim, so "# Title" must not appear as (or alongside) an <h1>.
@pytest.mark.parametrize(
    "payload",
    [
        {"body": "# Title\n\nSome **bold** text"},
        {"body": "# Title\n\nSome **bold** text", "mode": ""},
    ],
)
def test_json_plain_default_has_no_heading_markup(server, payload):
    text = view(server, post_json(server, payload))
    assert "<pre><code># Title\n\nSome **bold** text</code></pre>" in text
    assert "<h1" not in text
    assert "<strong>" not in text


# QA: "fenced code tokenization depends on language hint"
# Both tagged and untagged fences render as <pre><code> blocks; only the
# tagged one contains token <span> wrappers.
@pytest.mark.parametrize(
    "source,has_span",
    [
        ("```python\nprint('x')\n```", True),
        ("```\nprint('x')\n```", False),
    ],
)
def test_fenced_code_pre_code_and_span_by_language(server, source, has_span):
    text = render_md(server, source)
    assert "<pre><code>" in text
    m = re.search(r"<pre><code>(.*?)</code></pre>", text, re.S)
    assert m, text
    assert ("<span" in m.group(1)) is has_span


# QA: "ordered list allows non one numeric prefix"
# Any digit sequence followed by "." starts an ordered list rendered as <ol>.
@pytest.mark.parametrize("source", ["3. alpha\n4. beta", "7. alpha", "10. alpha\n11. beta"])
def test_ordered_list_non_one_prefix(server, source):
    text = render_md(server, source)
    assert "<ol>" in text
    assert "<li>alpha</li>" in text
